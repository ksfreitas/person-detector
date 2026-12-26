# Changelog

## Unreleased

### Added

- An "FPS" number per camera in Home Assistant: changes apply without a service restart and are saved in `config.yaml`.

### Changed

- Version 1.2.0. No upgrade step from 1.1.0.

## 1.1.0 - 2026-12-26

### Added

- A "Confidence" number per camera in Home Assistant: changes apply without a restart and are saved in `config.yaml`.
- Unit tests.

### Changed

- **Upgrade step required:** the configuration moved to `/etc/person-detector/config.yaml`, which is also the new default of `--config`. See "Upgrading from 1.0.x" in the README.
