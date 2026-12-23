pkgdatadir = PKGDATADIR

blueprints = custom_target('blueprints',
  input: files(
    'window.blp',
    'package-tile.blp',
    'package-details.blp',
    'search-page.blp',
    'browse-page.blp',
    'installed-page.blp',
    'tap-page.blp',
    'doctor-page.blp',
    'task-panel.blp',
    'brewfile-page.blp',
    'stats-dialog.blp',
  ),
  output: '.',
  command: [
    find_program('blueprint-compiler'),
    'batch-compile',
    '@OUTPUT@',
    '@CURRENT_SOURCE_DIR@',
    '@INPUT@',
  ],
)

gnome.compile_resources('tavern',
  'tavern.gresource.xml',
  gresource_bundle: true,
  install: true,
  install_dir: pkgdatadir,
  dependencies: blueprints,
)

configure_file(
  input: 'tavern.in',
  output: 'tavern',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

configure_file(
  input: 'tavern-search-provider.in',
  output: 'tavern-search-provider',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

# Install Python sources
tavern_sources = [
  '__init__.py',
  'main.py',
  'application.py',
  'logging_util.py',
  'window.py',
  'deeplink_router.py',
  'tap_choice_dialog.py',
  'page_factory.py',
  'backend.py',
  'backend_lifecycle.py',
  'backend_contracts.py',
  'backend_cache.py',
  'backend_remote.py',
  'backend_state.py',
  'backend_transport.py',
  'visual_state.py',
  'visual_fixture.py',
  'backend_ui.py',
  'brew_env.py',
  'brew_commands.py',
  'command_dialog.py',
  'maintenance_page.py',
  'brewfile_plan.py',
  'brewfile_document.py',
  'cache_policy.py',
  'state_db.py',
  'catalog_policy.py',
  'catalog_store.py',
  'package.py',
  'taps.py',
  'media.py',
  'url_security.py',
  'backend_icons.py',
  'git_forge.py',
  'loading_page.py',
  'package_tile.py',
  'package_details.py',
  'asset_loader.py',
  'readme_renderer.py',
  'external_links.py',
  'task_binding.py',
  'search_page.py',
  'browse_page.py',
  'installed_page.py',
  'tap_page.py',
  'doctor.py',
  'doctor_page.py',
  'task_manager.py',
  'task_panel.py',
  'tap_metadata.py',
  'global_progress.py',
  'brewfile_page.py',
  'search_provider.py',
  'search_service.py',
  'version_history_dialog.py',
  'screenshot_lightbox.py',
  'stats_dialog.py',
]

install_data(tavern_sources, install_dir: pkgdatadir / 'tavern')

install_data(
  'shell-search-provider-dbus-interfaces.xml',
  install_dir: pkgdatadir
)
