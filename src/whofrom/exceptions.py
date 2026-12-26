"""What whofrom raises when it has no data to answer from."""


class WhofromError(Exception):
    """The data file cannot be used."""


class ConfigError(WhofromError):
    """The same call fails again until something changes: a setting, a folder, a damaged data file, or
    the installed version."""


class TransientError(WhofromError):
    """The same call can succeed later: the network, GitHub's limit, or a release still being published."""
