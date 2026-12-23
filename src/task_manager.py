# task_manager.py - Centralized installation/removal task manager
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext
import os
import re
import signal
import subprocess
import threading

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import GLib, GObject
from .logging_util import get_logger
from .backend_contracts import PackageStateBackend

_log = get_logger('task_manager')
_ = gettext.gettext
ngettext = gettext.ngettext

CANCEL_GRACE_SECONDS = 5


# ── Brew output → friendly phase mapping ─────────────────────────
_PHASE_PATTERNS = [
    # (substring in brew output, user-visible label, progress fraction hint)
    # N.B. Order matters — "Uninstalling" contains "Installing" as a substring,
    # so more-specific patterns must come before less-specific ones.
    ('Downloading',           _('Downloading…'),       0.10),
    ('Already downloaded',    _('Downloading…'),       0.20),
    ('Fetching',              _('Fetching…'),          0.15),
    ('Uninstalling',          _('Removing…'),          0.50),
    ('Installing',            _('Installing…'),        0.40),
    ('Pouring',               _('Installing…'),        0.55),
    ('Unlinking',             _('Removing links…'),    0.60),
    ('Linking',               _('Finishing up…'),      0.75),
    ('Removing',              _('Removing…'),          0.55),
    ('Purging',               _('Removing…'),          0.65),
    ('Moving',                _('Finishing up…'),      0.70),
    ('Caveats',               _('Almost done…'),       0.85),
    ('Summary',               _('Finishing up…'),      0.90),
]


# Matches brew download progress bars: "######  15.3%"
_DOWNLOAD_BAR_RE = re.compile(r'^[#\s]{4,}\s+(\d+\.?\d*)\s*%\s*$')


def _parse_phase(line):
    """Parse a line of brew output and return (label, fraction) or None."""
    # Download progress bar — e.g. "######  15.3%" — map to 0.05–0.35 range
    m = _DOWNLOAD_BAR_RE.match(line.strip())
    if m:
        pct = float(m.group(1))
        return _('Downloading…'), 0.05 + (pct / 100.0) * 0.30

    for pattern, label, frac in _PHASE_PATTERNS:
        if pattern.lower() in line.lower():
            return label, frac
    return None


class TaskStatus:
    PENDING   = 'pending'
    RUNNING   = 'running'
    COMPLETED = 'completed'
    FAILED    = 'failed'
    CANCELLED = 'cancelled'


class TaskOperation:
    INSTALL   = 'install'
    REMOVE    = 'uninstall'
    UPGRADE   = 'upgrade'

    @staticmethod
    def title(op, name):
        """Title of *op* on one package. Whole phrases, so a catalog can reorder them.

        An operation without its own phrase shows its capitalized name.
        """
        return {
            TaskOperation.INSTALL: _('Installing {name}'),
            TaskOperation.REMOVE: _('Removing {name}'),
            TaskOperation.UPGRADE: _('Upgrading {name}'),
        }.get(op, _('{operation} {name}')).format(operation=op.title(), name=name)

    @staticmethod
    def batch_title(op, count):
        """Title of *op* on several packages."""
        return {
            TaskOperation.INSTALL: ngettext(
                'Installing {count} package', 'Installing {count} packages', count),
            TaskOperation.REMOVE: ngettext(
                'Removing {count} package', 'Removing {count} packages', count),
            TaskOperation.UPGRADE: ngettext(
                'Upgrading {count} package', 'Upgrading {count} packages', count),
        }.get(op, ngettext(
            '{operation} {count} package', '{operation} {count} packages', count),
        ).format(operation=op.title(), count=count)


# "X was installed from tap A but you are trying to install from tap B"
_MULTI_TAP_RE = re.compile(
    r'(\S+) was installed from the (\S+) tap\s+'
    r'but you are trying to install it from the (\S+) tap',
    re.IGNORECASE,
)

# "X exists in multiple taps: * tap/a/x  * tap/b/x"
_AMBIGUOUS_TAP_RE = re.compile(r'^\s*\*\s+([\w\-./]+)', re.MULTILINE)


class Task(GObject.Object):
    """A single package operation tracked by the TaskManager."""

    __gtype_name__ = 'TavernTask'

    # Properties observable from UI
    status       = GObject.Property(type=str, default=TaskStatus.PENDING)
    progress     = GObject.Property(type=float, default=0.0)   # 0.0 – 1.0
    status_text  = GObject.Property(type=str, default=_('Waiting…'))
    error_detail = GObject.Property(type=str, default='')

    # Set when a multi-tap conflict is detected: {'installed_tap': str, 'target_tap': str}
    conflict_info = None
    # Set when a formula/cask exists in multiple taps: [fully/qualified/name, ...]
    ambiguous_taps = None
    # Fully-qualified install name override (e.g. 'ublue-os/tap/antigravity-cli-linux')
    qualified_install_name = None

    __gsignals__ = {
        'finished': (GObject.SignalFlags.RUN_LAST, None, (bool,)),  # success
    }

    def __init__(self, package, operation, packages=None, command=None, title=None, **kwargs):
        super().__init__(**kwargs)
        self.package   = package
        self.packages = list(packages if packages is not None else [package])
        self.command = tuple(command) if command is not None else None
        self._title = title
        self.operation = operation          # TaskOperation.*
        self._process  = None
        self._output_lines = []            # literal transcript for task diagnostics
        self._cancel_requested = threading.Event()
        self.preflight = None

    # ── Read-only helpers ────────────────────────────────────────
    @property
    def title(self):
        if self._title is not None:
            return self._title
        if len(self.packages) > 1:
            return TaskOperation.batch_title(self.operation, len(self.packages))
        return TaskOperation.title(
            self.operation, self.package.display_name or self.package.name)

    @property
    def is_active(self):
        return self.status in (TaskStatus.PENDING, TaskStatus.RUNNING)

    # ── Internal API (called from worker thread via GLib.idle_add) ──
    def _set_running(self):
        self.status = TaskStatus.RUNNING
        self.status_text = _('Starting…')
        self.progress = 0.05
        for package in self.packages:
            package.task_active   = True
            package.task_progress = 0.05
            package.task_label    = _('Starting…')

    def _update_phase(self, label, fraction):
        self.status_text = label
        if fraction > self.progress:
            self.progress = fraction
        for package in self.packages:
            package.task_label = label
            if fraction > package.task_progress:
                package.task_progress = fraction

    def _reset_packages(self):
        for package in self.packages:
            package.task_active = False
            package.task_progress = 0.0
            package.task_label = ''

    def _set_completed(self):
        self.status = TaskStatus.COMPLETED
        self.progress = 1.0
        self.status_text = _('Done')
        self._reset_packages()
        self.emit('finished', True)

    def _set_failed(self, detail=''):
        self.status = TaskStatus.FAILED
        self.error_detail = detail
        self.status_text = _('Failed')
        self._reset_packages()
        self.emit('finished', False)

    def _set_cancelled(self):
        self.status = TaskStatus.CANCELLED
        self.status_text = _('Cancelled')
        self.error_detail = ''
        self._reset_packages()
        self.emit('finished', False)


class TaskManager(GObject.Object):
    """Singleton-ish manager that owns all tasks and runs them sequentially."""

    __gtype_name__ = 'TavernTaskManager'

    active_count = GObject.Property(type=int, default=0)

    __gsignals__ = {
        'task-added':    (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'task-changed':  (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'task-finished': (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    def __init__(self, backend: PackageStateBackend, **kwargs):
        super().__init__(**kwargs)
        self._backend = backend
        self._tasks = []           # all tasks (recent history + active)
        self._queue = []           # tasks waiting to run
        self._running = False
        self._lock = threading.Lock()
        self.install_preview = None

    # ── Public API ───────────────────────────────────────────────
    @property
    def tasks(self):
        return list(self._tasks)

    def get_task_for_package(self, package):
        """Return the active task for *package*, or None."""
        for t in reversed(self._tasks):
            if package in t.packages and t.is_active:
                return t
        return None

    def submit(self, package, operation):
        """Queue *operation* on *package*. Returns the new Task."""
        _log.info('Submitting task: %s %s (%s)',
                  operation, package.name, package.pkg_type)
        task = Task(package, operation)
        return self._enqueue(task)

    def _enqueue(self, task):
        task.connect('notify', lambda *a: GLib.idle_add(self.emit, 'task-changed', task))
        self._tasks.append(task)
        with self._lock:
            self._queue.append(task)
            _log.debug('Queue depth after submit: %d', len(self._queue))
        self._update_active_count()
        self.emit('task-added', task)
        self._maybe_start_next()
        return task

    def submit_command(self, args, title, preflight=None):
        """Queue an explicitly confirmed internal command, never a shell string."""
        if isinstance(args, str) or not args or not all(isinstance(a, str) for a in args):
            raise ValueError('Command must be a nonempty argv sequence')
        task = Task(None, args[0], packages=[], command=args, title=title)
        task.preflight = preflight
        return self._enqueue(task)

    def submit_many(self, packages, operation):
        """Queue one compatible Homebrew transaction for several packages."""
        packages = list(dict.fromkeys(packages))
        if not packages:
            return None
        if len(packages) == 1:
            return self.submit(packages[0], operation)
        task = Task(packages[0], operation, packages=packages)
        task.connect('notify', lambda *a: GLib.idle_add(self.emit, 'task-changed', task))
        self._tasks.append(task)
        with self._lock:
            self._queue.append(task)
        self._update_active_count()
        self.emit('task-added', task)
        self._maybe_start_next()
        return task

    # ── Convenience wrappers ─────────────────────────────────────
    def install(self, package):
        return self.install_qualified(package, None)

    def remove(self, package):
        return self.submit(package, TaskOperation.REMOVE)

    def upgrade(self, package):
        return self.submit(package, TaskOperation.UPGRADE)

    def upgrade_many(self, packages):
        return self.submit_many(packages, TaskOperation.UPGRADE)

    def cancel(self, task):
        """Cancel a pending task or interrupt the active process group."""
        with self._lock:
            if task.status == TaskStatus.PENDING and task in self._queue:
                self._queue.remove(task)
                GLib.idle_add(task._set_cancelled)
                GLib.idle_add(self._finish_task, task)
                return True
            process = task._process if task.status == TaskStatus.RUNNING else None

        if process is None:
            return False
        task._cancel_requested.set()
        try:
            if os.name == 'posix':
                os.killpg(os.getpgid(process.pid), signal.SIGINT)
            else:
                process.terminate()
        except (ProcessLookupError, OSError):
            _log.debug('Task process already exited while cancelling %s', task.title)
        threading.Thread(
            target=self._terminate_after_grace,
            args=(process,), daemon=True, name='tavern-task-cancel',
        ).start()
        return True

    @staticmethod
    def _terminate_after_grace(process, timeout=CANCEL_GRACE_SECONDS):
        """Wait for a graceful interrupt, then stop the whole process group."""
        try:
            process.wait(timeout=timeout)
            return False
        except subprocess.TimeoutExpired:
            pass
        try:
            if os.name == 'posix':
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            else:
                process.kill()
            return True
        except (ProcessLookupError, OSError):
            return False

    # ── Internal runner ──────────────────────────────────────────
    def _maybe_start_next(self):
        with self._lock:
            if self._running or not self._queue:
                return
            task = self._queue.pop(0)
            self._running = True
        _log.debug('Starting worker thread for: %s', task.title)
        thread = threading.Thread(target=self._run_task, args=(task,), daemon=True)
        thread.start()

    def _run_task(self, task):
        from .brew_env import build_command

        GLib.idle_add(task._set_running)

        try:
            if task.command is not None:
                args = list(task.command)
            else:
                from .brew_commands import operation_args
                names = [package.full_name or package.name for package in task.packages]
                if len(names) <= 1:
                    names = [task.package.name]
                args = operation_args(
                    task.operation, names, cask=task.package.pkg_type == 'cask',
                    qualified=task.qualified_install_name)
            cmd = build_command(args)
            _log.info('Running brew command: %s', ' '.join(cmd))
            if task.preflight is not None:
                task.preflight()
            from .brew_env import command_env
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                start_new_session=(os.name == 'posix'),
                env=command_env(),
            )
            task._process = process
            _log.debug('Subprocess PID: %d', process.pid)

            for line in process.stdout:
                line = line.rstrip('\n')
                task._output_lines.append(line)
                parsed = _parse_phase(line)
                if parsed:
                    label, frac = parsed
                    GLib.idle_add(task._update_phase, label, frac)

            process.wait()
            cancelled = task._cancel_requested.is_set()
            success = process.returncode == 0 and not cancelled
            _log.info('Brew exited: %s  rc=%d  lines=%d',
                      task.title, process.returncode, len(task._output_lines))

            if cancelled:
                GLib.idle_add(task._set_cancelled)
            elif success:
                GLib.idle_add(self._apply_task_success, task)
            else:
                detail = self._extract_error(task._output_lines)
                conflict = self._detect_multi_tap_conflict(task._output_lines) if task.package else None
                ambiguous = self._detect_ambiguous_taps(task._output_lines) if task.package else None
                _log.warning('Task failed: %s — %s', task.title, detail[:200])
                GLib.idle_add(self._apply_task_failure, task, detail, conflict, ambiguous)

        except Exception as e:
            _log.exception('Exception running task %s', task.title)
            GLib.idle_add(task._set_failed, str(e))

        finally:
            with self._lock:
                self._running = False
            GLib.idle_add(self._finish_task, task)

    MAX_FINISHED_HISTORY = 20

    def _finish_task(self, task):
        self._update_active_count()
        self.emit('task-finished', task)
        # Cap retained history so finished tasks (and the Packages/output
        # they reference) don't accumulate for the app's lifetime.
        finished = [t for t in self._tasks if not t.is_active]
        if len(finished) > self.MAX_FINISHED_HISTORY:
            drop = set(finished[:-self.MAX_FINISHED_HISTORY])
            self._tasks = [t for t in self._tasks if t not in drop]
        # Schedule next queued task
        self._maybe_start_next()

    def clear_finished(self):
        """Drop all finished tasks from history (task panel Clear button)."""
        self._tasks = [t for t in self._tasks if t.is_active]

    def _apply_task_success(self, task):
        self._update_package_state(task)
        task._set_completed()

    def _apply_task_failure(self, task, detail, conflict, ambiguous):
        if conflict:
            installed_tap, target_tap = conflict
            task.conflict_info = {
                'installed_tap': installed_tap,
                'target_tap': target_tap,
            }
            _log.info('Multi-tap conflict for %s: installed from %s, tried %s',
                      task.package.name, installed_tap, target_tap)

        if ambiguous:
            task.ambiguous_taps = ambiguous
            _log.info('Ambiguous taps for %s: %s', task.package.name, ambiguous)
            
        task._set_failed(detail)

    def _update_package_state(self, task):
        """Update package state through the backend's public contract."""
        backend = self._backend
        for pkg in task.packages:
            if task.operation in (TaskOperation.INSTALL, TaskOperation.UPGRADE):
                backend.set_package_installed(pkg, True)
            elif task.operation == TaskOperation.REMOVE:
                backend.set_package_installed(pkg, False)

    def _update_active_count(self):
        count = sum(1 for t in self._tasks if t.is_active)
        if self.active_count != count:
            self.active_count = count

    @staticmethod
    def _extract_error(lines):
        """Pull a short human-readable error from brew output."""
        error_lines = []
        capture = False
        for ln in lines:
            low = ln.lower()
            if 'error' in low or 'fatal' in low or 'failed' in low:
                capture = True
            if capture:
                error_lines.append(ln)
            if len(error_lines) >= 6:
                break
        if error_lines:
            return '\n'.join(error_lines)
        return '\n'.join(lines[-4:]) if lines else _('Unknown error')

    @staticmethod
    def _detect_multi_tap_conflict(lines):
        """Return (installed_tap, target_tap) if a multi-tap conflict is present, else None."""
        text = '\n'.join(lines)
        m = _MULTI_TAP_RE.search(text)
        if m:
            return m.group(2), m.group(3)
        return None

    @staticmethod
    def _detect_ambiguous_taps(lines):
        """Return list of fully-qualified names if an ambiguous-tap error is present, else None."""
        text = '\n'.join(lines)
        if 'exists in multiple taps' not in text.lower():
            return None
        matches = _AMBIGUOUS_TAP_RE.findall(text)
        return matches if len(matches) >= 2 else None

    def install_qualified(self, package, qualified_name):
        """Install a package using a fully-qualified tap/name, e.g. ublue-os/tap/foo."""
        from .brew_commands import package_args
        task = Task(package, TaskOperation.INSTALL,
                    command=package_args(TaskOperation.INSTALL, package, qualified_name))
        task.qualified_install_name = qualified_name
        if self.install_preview is not None:
            self.install_preview(task, lambda: self._enqueue(task))
        else:
            self._enqueue(task)
        return task
