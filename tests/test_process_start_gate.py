# test_process_start_gate.py - every place that starts a process is listed and checked
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The class: text from outside the app (a file name, a line of an opened
# Brewfile, a string from D-Bus or from a tap) reaches a command line in a
# position where the program reads it as an option. A value that begins with
# '-' or '@' is then acted on by the program that is started.
#
# This file is the gate for that class (decision on tuna-os/mariner#233):
#   1. It reads src/ and finds every call that starts a process or hands a URI
#      to the desktop. A call at a place that is not in SITES fails the test.
#   2. Each SITES entry names the function that builds the command line for
#      that place. Each such function has a check in BUILDER_CHECKS that feeds
#      it values beginning with '-' and '@'.
#   3. A place with a fixed command line (no outside text) is listed with
#      builder=None; the test then checks that the command line has no name
#      other than those in `fixed_names`.
# A SITES entry and its check land together. tools/ holds maintainer scripts
# whose arguments come from workflow inputs; they are not part of this scan.

import ast
from pathlib import Path

import pytest

from tavern import brew_commands as bc
from tavern import brew_env, external_links

SRC = Path(__file__).parents[1] / 'src'

HOSTILE = ('-x', '--help', '@x', '@', '-', '--', '-rf', '@file')

_CALLS = {
    'subprocess.run', 'subprocess.Popen', 'subprocess.call', 'subprocess.check_call',
    'subprocess.check_output', 'subprocess.getoutput', 'subprocess.getstatusoutput',
    'os.system', 'os.popen', 'os.posix_spawn', 'os.posix_spawnp', 'pty.spawn',
    'Gio.Subprocess.new', 'Gio.Subprocess', 'Gio.SubprocessLauncher.new',
    'Gio.AppInfo.launch_default_for_uri', 'Gio.AppInfo.launch_default_for_uri_async',
    'Gio.AppInfo.create_from_commandline', 'Gtk.UriLauncher.new', 'Gtk.FileLauncher.new',
    'Gtk.show_uri', 'asyncio.create_subprocess_exec', 'asyncio.create_subprocess_shell',
}
_PREFIXES = ('os.exec', 'os.spawn', 'GLib.spawn_')
_IMPORTED_NAMES = {
    'subprocess': {'run', 'Popen', 'call', 'check_call', 'check_output', 'getoutput',
                   'getstatusoutput'},
    'os': {'system', 'popen', 'posix_spawn', 'posix_spawnp', 'execv', 'execve', 'execvp',
           'execvpe', 'execl', 'execle', 'execlp', 'execlpe', 'spawnv', 'spawnve',
           'spawnvp', 'spawnvpe', 'spawnl', 'spawnle', 'spawnlp', 'spawnlpe'},
}

# (file under src/, enclosing function) -> what is there.
#   calls:       how many process-starting calls the function holds
#   builder:     name of the function that builds the command line, or None
#   fixed_names: for builder=None, names the command line may mention (constants only)
SITES = {
    ('backend_remote.py', 'get_package_info'): dict(calls=1, builder='info_args'),
    ('backend_state.py', '_get_installed'): dict(calls=2, builder=None, fixed_names={'backend_transport._brew_cmd'}),
    ('backend_state.py', '_check_outdated'): dict(calls=1, builder=None, fixed_names={'backend_transport._brew_cmd'}),
    ('backend_state.py', '_load_pinned'): dict(calls=1, builder=None, fixed_names={'backend_transport._brew_cmd'}),
    ('backend_state.py', '_run_pin_operation'): dict(calls=1, builder='pin_args'),
    ('brew_commands.py', 'run_read'): dict(calls=1, builder='run_read_args'),
    ('brew_env.py', '_find_brew'): dict(calls=2, builder=None, fixed_names={'script'}),
    ('external_links.py', 'open_brew_link'): dict(calls=1, builder='brew_link_uri'),
    ('external_links.py', 'open_flatpak_app_page'): dict(calls=1, builder='appstream_open_argv'),
    ('external_links.py', 'open_web_link'): dict(calls=1, builder='web_link_uri'),
    ('task_manager.py', '_run_task'): dict(calls=1, builder='operation_args'),
    ('taps.py', '_read_trusted_taps'): dict(calls=1, builder=None, fixed_names={'backend_transport._brew_cmd', 'timeout'}),
    ('taps.py', '_trust_tap_thread'): dict(calls=1, builder='trust_args'),
    ('taps.py', '_untrust_tap_thread'): dict(calls=1, builder='trust_args'),
    ('taps.py', '_load_tap_trust_status_thread'): dict(calls=1, builder='tap_info_args'),
    ('taps.py', '_run_tap_operation'): dict(calls=1, builder='tap_args'),
    ('taps.py', 'get_tap_metadata'): dict(calls=3, builder='git_tap_args'),
    ('taps.py', '_run_tap_update'): dict(calls=1, builder='git_tap_args'),
    ('window.py', '_on_response'): dict(calls=1, builder='build_terminal_install_argv'),
}


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return '.'.join(reversed(parts))
    return None


def _is_start(name):
    return name is not None and (name in _CALLS or name.startswith(_PREFIXES))


def _scan():
    """Return ({(file, function): [call nodes]}, [problems])."""
    found, problems = {}, []
    for path in sorted(SRC.glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in _IMPORTED_NAMES:
                hit = {a.name for a in node.names} & _IMPORTED_NAMES[node.module]
                if hit:
                    problems.append(
                        f'{path.name}:{node.lineno} imports {sorted(hit)} from {node.module}; '
                        f'call it as {node.module}.<name> so the gate can see it')
            if not isinstance(node, ast.Call):
                continue
            # Gtk.UriLauncher.new(uri).launch(...): the dotted name of the inner call.
            if not _is_start(_dotted(node.func)):
                continue
            scope = node
            while scope in parents and not isinstance(
                    scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = parents[scope]
            func = scope.name if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else '<module>'
            found.setdefault((path.name, func), []).append(node)
    return found, problems


def test_scan_sees_the_call_forms_it_claims_to():
    tree = ast.parse('import subprocess, os\nsubprocess.run(["a"])\nos.execvp("a", [])\n')
    names = [_dotted(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert [n for n in names if _is_start(n)] == ['subprocess.run', 'os.execvp']


def test_every_process_start_is_listed():
    found, problems = _scan()
    for key, calls in sorted(found.items()):
        if key not in SITES:
            problems.append(
                f'{key[0]}:{calls[0].lineno} starts a process in {key[1]}() and is not in SITES; '
                'add an entry that names the function building its command line, '
                'with a hostile-value check in BUILDER_CHECKS')
        elif SITES[key]['calls'] != len(calls):
            problems.append(
                f'{key[0]} {key[1]}() holds {len(calls)} process-starting calls, '
                f'SITES says {SITES[key]["calls"]}')
    for key in SITES:
        if key not in found:
            problems.append(f'SITES lists {key}, which starts no process; remove the entry')
    assert not problems, '\n'.join(problems)


def test_fixed_command_lines_hold_no_outside_text():
    found, _ = _scan()
    problems = []
    for key, entry in SITES.items():
        if entry['builder'] is not None:
            continue
        for call in found.get(key, []):
            if not call.args:
                continue
            nodes = list(ast.walk(call.args[0]))
            # A listed dotted name is one fixed name, not an attribute of a value.
            fixed = [n for n in nodes if isinstance(n, ast.Attribute)
                     and _dotted(n) in entry['fixed_names']]
            skip = {id(part) for n in fixed for part in ast.walk(n)}
            nodes = [n for n in nodes if id(n) not in skip]
            names = {n.id for n in nodes if isinstance(n, ast.Name)}
            attrs = [n for n in nodes if isinstance(n, (ast.Attribute, ast.Subscript, ast.JoinedStr))]
            extra = names - entry['fixed_names']
            if extra or attrs:
                problems.append(f'{key[0]}:{call.lineno} {key[1]}() is listed as fixed but its '
                                f'command line uses {sorted(extra) or "an attribute or f-string"}')
    assert not problems, '\n'.join(problems)


def _after_double_dash_or_refused(argv, value):
    """The value sits after '--', is inside a URI/absolute path, or the builder refused."""
    for i, part in enumerate(argv):
        if part == value:
            return '--' in argv[:i]
    return True  # the value is only a part of a longer argument


def _refused(call, *args):
    try:
        call(*args)
    except ValueError:
        return True
    return False


def _check_name_builder(build):
    for value in HOSTILE:
        assert _refused(build, value), f'{value!r} reached the command line'


def _check_uri_builder(build, prefix):
    for value in HOSTILE:
        result = build(value)
        argv = result if isinstance(result, list) else [result]
        assert all(part == prefix or part.startswith(prefix) or part == 'xdg-open'
                   for part in argv), argv


def _info_args():
    for kind in ('formula', 'cask'):
        _check_name_builder(lambda v, k=kind: bc.info_args(k, v))


def _pin_args():
    for op in ('pin', 'unpin'):
        _check_name_builder(lambda v, o=op: bc.pin_args(o, v))


def _tap_args():
    for op in ('tap', 'untap'):
        _check_name_builder(lambda v, o=op: bc.tap_args(o, v))


def _trust_args():
    for op in ('trust', 'untrust'):
        _check_name_builder(lambda v, o=op: bc.trust_args(o, v))


def _operation_args():
    for op in ('install', 'uninstall', 'upgrade'):
        for cask in (False, True):
            for value in HOSTILE:
                assert _refused(lambda v: bc.operation_args(op, [v], cask=cask), value)
                assert _refused(lambda v: bc.operation_args(op, ['ok', v], cask=cask), value)
                assert _refused(lambda v: bc.operation_args(op, ['ok'], qualified=v), value)


def _run_read_args():
    # run_read adds no text of its own; the callers' builders do, and each is
    # checked here: package_args, version_install_args.
    def pkg(v):
        return type('P', (), dict(name=v, full_name='', pkg_type='formula'))()
    for value in HOSTILE:
        assert _refused(bc.package_args, 'install', pkg(value))
        assert _refused(bc.package_args, 'install', pkg('ok'), value)
        assert _refused(bc.version_install_args, value, '1.0')
        assert _refused(bc.version_install_args, 'ok', value)


def _git_tap_args():
    # git is run as ['git', '-C', <path from brew>, ...fixed]; the path follows
    # -C, which takes a value, so a leading '-' is read as that value.
    from tavern import taps
    assert hasattr(taps, 'git_tap_args')
    for value in HOSTILE:
        argv = taps.git_tap_args(value, 'rev-parse', '--short', 'HEAD')
        assert argv[:3] == ['git', '-C', argv[2]] and argv[2].startswith('/'), argv


def _terminal_argv():
    for flatpak in (False, True):
        for value in HOSTILE:
            if value in ('-', '--', '-x', '--help', '-rf'):
                assert _refused(lambda v: brew_env.build_terminal_install_argv(
                    v, ['true'], in_flatpak=flatpak), value)
            elif value.startswith('@'):
                assert _refused(lambda v: brew_env.build_terminal_install_argv(
                    v, ['true'], in_flatpak=flatpak), value)
            # The install command goes through shlex.join into one bash -c script.
            argv = brew_env.build_terminal_install_argv('xterm', [value], in_flatpak=flatpak)
            benign = brew_env.build_terminal_install_argv('xterm', ['ok'], in_flatpak=flatpak)
            assert argv[:-1] == benign[:-1] and argv[-2] == '-c', argv


def _brew_link_uri():
    for value in HOSTILE:
        assert external_links.brew_link_uri(value).startswith('brew://')


def _appstream_argv():
    for value in HOSTILE:
        assert _refused(external_links.appstream_open_argv, value)
    argv = external_links.appstream_open_argv('org.example.App')
    assert argv == ['xdg-open', 'appstream://org.example.App']


def _web_link_uri():
    for value in HOSTILE:
        assert _refused(external_links.web_link_uri, value)


BUILDER_CHECKS = {
    'info_args': _info_args,
    'pin_args': _pin_args,
    'tap_args': _tap_args,
    'tap_info_args': lambda: _check_name_builder(bc.tap_info_args),
    'trust_args': _trust_args,
    'operation_args': _operation_args,
    'run_read_args': _run_read_args,
    'git_tap_args': _git_tap_args,
    'build_terminal_install_argv': _terminal_argv,
    'brew_link_uri': _brew_link_uri,
    'appstream_open_argv': _appstream_argv,
    'web_link_uri': _web_link_uri,
}


def test_every_builder_has_a_hostile_value_check():
    named = {entry['builder'] for entry in SITES.values() if entry['builder']}
    assert named == set(BUILDER_CHECKS), (
        f'builders without a check: {sorted(named - set(BUILDER_CHECKS))}; '
        f'checks without a site: {sorted(set(BUILDER_CHECKS) - named)}')


@pytest.mark.parametrize('builder', sorted(BUILDER_CHECKS))
def test_builder_refuses_or_fences_hostile_values(builder):
    BUILDER_CHECKS[builder]()
