"""The routes of the versions of the box: see dac/updates.py, which the helper runs."""
from .. import helper
from .common import ApiError


def get_status(req):
    return 200, helper.call("update_state")


def get_update(req):
    return 200, helper.call("update_look")


def post_update(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to update")
    return 202, helper.call("update")


def post_rollback(req):
    if req.json().get("confirm") is not True:
        raise ApiError(400, "confirm must be true to go back")
    return 202, helper.call("rollback")
