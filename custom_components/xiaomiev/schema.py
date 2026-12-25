"""Match the validators in the running HA version, regardless of other add-ons."""

from homeassistant import data_entry_flow

if hasattr(data_entry_flow, "probatio"):
    import probatio as p
else:
    import voluptuous as p

__all__ = ["p"]
