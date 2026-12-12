"""Configuration lifecycle commands."""

from scheduler.config import CombinedConfig, ValidationError


def new_config(session):
    """Start a fresh configuration and confirm the action to the user."""
    session.new_config()
    print(
        "Started a new configuration with one placeholder room, course, faculty "
        "member and class pattern. Edit or replace them."
    )


def load_config(session, path):
    """Load and validate a configuration from the supplied path."""
    session.load(path)
    print(f"Loaded and validated '{path}'.")


def save_config(session, path=None):
    """Save the active configuration to a path."""
    target = session.save(path)
    print(f"Saved configuration to '{target}'.")


def print_config(session):
    """Print the active configuration as formatted JSON."""
    config = session.require_config()
    print(config.model_dump_json(indent=2))


def revalidate(session):
    """Re-run full validation on the active configuration.

    Returns None when it is valid, otherwise the library's ValidationError,
    so the CLI can print it and the GUI can turn it into plain-language
    messages. Raises ConfigError when nothing is loaded."""
    config = session.require_config()
    try:
        validate_config_data(config.model_dump())
    except ValidationError as error:
        return error
    return None


def validate_config(session):
    """Revalidate the active configuration and report the result."""
    error = revalidate(session)
    if error is not None:
        print(f"Configuration is INVALID: {error}")
        return
    print("Configuration is valid.")


def validate_config_data(data):
    """Validate plain configuration data against the complete CombinedConfig.

    Returns the validated model. Raises the library's ValidationError if the
    data is invalid; nothing is stored or changed. Single entry point for
    whole-configuration validation (Sprint 2 Sections 3 and 10).

    Not to be confused with the library's own
    scheduler.validate_combined_config_data, which does not raise and returns
    a structured result instead.
    """
    return CombinedConfig.model_validate(data)
