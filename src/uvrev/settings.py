"""The settings of uvrev: their defaults, validation and where they come from.

Loaded with typed-settings from the ``[uvrev]`` table of the config file, the
files in ``UVREV_SETTINGS`` and ``UVREV_*`` environment variables.
Its constants and the location of the config file are in ``constants.py``.
"""

from dataclasses import dataclass, field

import typed_settings as ts

from . import constants


class RemovedSetting(str):
    """A setting uvrev no longer uses: any value is ignored with a warning.

    The field stays, as typed-settings refuses unknown settings: a config file
    that still sets it keeps working. Any value is stored as text, the default
    is empty (see ``Settings.removed``, the hints are in
    ``constants.REMOVED_SETTINGS``).

    >>> bool(RemovedSetting()), RemovedSetting(["3.12"])
    (False, "['3.12']")
    """

    __slots__ = ()


def split_versions(versions: tuple[str, ...]) -> tuple[str, ...]:
    """Split entries like "3.12,3.14" and check the format major.minor

    typed-settings splits environment variables at ":" only, so the comma
    separated form of ``UVREV_PYTHON_VERSIONS_EXTRA`` works as well.

    >>> split_versions(("3.12, 3.14", "3.13"))
    ('3.12', '3.14', '3.13')
    >>> split_versions(("3.x",))
    Traceback (most recent call last):
    ...
    ValueError: python_versions_extra (UVREV_PYTHON_VERSIONS_EXTRA) must be given as major.minor (e.g. 3.14), not '3.x'
    """
    split = tuple(
        version.strip()
        for entry in versions
        for version in entry.split(",")
        if version.strip()
    )
    for version in split:
        if not constants.PYTHON_MINOR_VERSION.fullmatch(version):
            raise ValueError(
                f"python_versions_extra ({constants.PYTHON_VERSIONS_EXTRA_ENV}) must be "
                f"given as major.minor (e.g. 3.14), not {version!r}"
            )
    return split


@dataclass(frozen=True)
class Settings:
    """Settings of uvrev

    >>> Settings(python_versions_extra=("3.14",))
    Settings(protect=True, chmod_command='chmod', protect_mode='a-w', unprotect_mode='u+w', compile_bytecode=True, python_versions_extra=('3.14',), verify_after_change=False, python_versions_supported='')
    """

    # Make the .venv read-only, so it can only be changed by uvrev
    protect: bool = True
    # Command used to change the permissions (name or path)
    chmod_command: str = "chmod"
    # Mode for `chmod -R <mode> .venv` to protect the .venv
    protect_mode: str = "a-w"
    # Mode for `chmod -R <mode> .venv` to make the .venv writable again
    unprotect_mode: str = "u+w"
    # Compile bytecode on install, a protected .venv can not cache it later
    compile_bytecode: bool = True
    # Python versions (major.minor) the environments are resolved for as well
    # (tool.uv.environments), besides the version of their interpreter: to
    # prepare an upgrade of Python
    python_versions_extra: tuple[str, ...] = ()
    # Run `uvrev verify --fix` after every change of an environment
    verify_after_change: bool = False
    # removed in 0.8, see constants.REMOVED_SETTINGS
    python_versions_supported: RemovedSetting = field(default_factory=RemovedSetting)

    def __post_init__(self) -> None:
        # frozen dataclass: bypass __setattr__ to store the split versions
        object.__setattr__(
            self,
            "python_versions_extra",
            split_versions(self.python_versions_extra),
        )

    def removed(self) -> tuple[str, ...]:
        """The names of the removed settings that are set (they are ignored)

        >>> Settings(python_versions_supported=RemovedSetting("3.12")).removed()
        ('python_versions_supported',)
        >>> Settings().removed()
        ()
        """
        return tuple(
            name
            for name, value in vars(self).items()
            if isinstance(value, RemovedSetting) and value
        )


def load_settings() -> Settings:
    """Load the settings.

    Sources, later ones win:

    1. the defaults
    2. the ``[uvrev]`` table of the settings file (see :func:`config_file`)
    3. files listed in the environment variable ``UVREV_SETTINGS``
       (separated by ``:``, ``config_files_var`` of typed-settings)
    4. environment variables like ``UVREV_PROTECT=false``

    Raises:
        typed_settings.exceptions.TsError: If the settings are invalid.
    """
    return ts.load(Settings, constants.APPNAME, config_files=(constants.config_file(),))
