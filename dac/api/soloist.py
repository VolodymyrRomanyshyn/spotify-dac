"""The routes of Soloist on the Settings page: see dac/soloist.py."""
from .. import helper, soloist


def get_soloist(req):
    return 200, soloist.state()


def post_check(req):
    return 200, helper.call("soloist_check")


def post_update(req):
    return 202, helper.call("soloist_update")
