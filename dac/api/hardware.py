"""Hardware settings: the case, its pins and the fan. The services that use them follow, see apply.py.

The pin that keeps the case powered is only shown: the wrong one switches the box off. The installer sets it.
"""
from .. import settings
from . import apply
from .common import ApiError

FIELDS = {"case": "CASE", "fan_enabled": "FAN_ENABLED", "power_pin": "POWER_PIN", "reset_pin": "RESET_PIN", "led_pin": "LED_PIN",
          "fan_pin": "FAN_PIN"}


def get_hardware(req):
    values = settings.current()
    hat = values["AUDIO_OUTPUT"] == "hat"
    return 200, {
        "case": values["CASE"],
        "pins": {key: int(values[key]) for key in ("POWER_PIN", "RESET_PIN", "LED_PIN")},
        "power_enable_pin": int(values["POWER_EN_PIN"]),
        "fan": {"enabled": values["FAN_ENABLED"] == "yes", "pin": int(values["FAN_PIN"])},
        "hat": hat,
        "hat_pins": sorted(settings.HAT_PINS) if hat else [],
    }


def post_hardware(req):
    body = req.json()
    if not body:
        raise ApiError(400, "nothing to save")
    changes = {key: apply.as_text(body[field]) for field, key in FIELDS.items() if field in body}
    if "fan_enabled" in body:
        if not isinstance(body["fan_enabled"], bool):
            raise ApiError(400, "fan_enabled must be true or false")
        changes["FAN_ENABLED"] = "yes" if body["fan_enabled"] else "no"
    saved = apply.save(changes)
    if saved.stopped:
        apply.undo(saved)
        names = " and the ".join(apply.CASE_SERVICES[name] for name in sorted(saved.stopped))
        reason = "The pins of the case are free after the next start of the box." if saved.old["CASE"] != saved.new["CASE"] == "none" else "Is a pin used by something else?"
        raise ApiError(409, f"The {names} did not start with these pins, so the settings from before are back. {reason}")
    return 200, {"saved": sorted(changes), "restarted": saved.done}
