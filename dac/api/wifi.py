"""The routes of the Wi-Fi settings: see dac/network.py, which the helper runs."""
from .. import helper


def _ask(action, req, **values):
    # the setup page of the hotspot has no login, see captive.py
    return helper.call(action, setup_page=req.setup_page, **values)


def _tried(result):
    return (200 if result["ok"] else 422), result


def get_network(req):
    return 200, _ask("network", req)


def post_scan(req):
    return 200, _ask("network_scan", req)


def post_save(req):
    body = req.json()
    return _tried(_ask("network_save", req, name=body.get("name", ""), password=body.get("password")))


def post_forget(req):
    return 200, _ask("network_forget", req, name=req.json().get("name", ""))


def post_move(req):
    body = req.json()
    return 200, _ask("network_move", req, name=body.get("name", ""), direction=body.get("direction", ""))


def post_switch(req):
    return _tried(_ask("network_switch", req, name=req.json().get("name", "")))


def post_hotspot(req):
    return 200, _ask("hotspot", req, on=bool(req.json().get("on")))


def post_hotspot_allowed(req):
    return 200, _ask("hotspot_allowed", req, allowed=bool(req.json().get("allowed")))


def post_hotspot_password(req):
    return 200, _ask("hotspot_password", req, password=req.json().get("password", ""))


# every Wi-Fi API route; the main server and the hotspot's port-80 server both use this list
ROUTES = {
    ("GET", "/api/network"): get_network,
    ("POST", "/api/network/scan"): post_scan,
    ("POST", "/api/network/save"): post_save,
    ("POST", "/api/network/forget"): post_forget,
    ("POST", "/api/network/move"): post_move,
    ("POST", "/api/network/switch"): post_switch,
    ("POST", "/api/network/hotspot"): post_hotspot,
    ("POST", "/api/network/hotspot-allowed"): post_hotspot_allowed,
    ("POST", "/api/network/hotspot-password"): post_hotspot_password,
}
