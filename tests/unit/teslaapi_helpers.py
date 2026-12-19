import re
import time
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from tests.unit.teslatokens import (
    FakeMaster,
    fleet_token,
    make_jwt,
    new_api,
    wire_reads,
)
from unittest.mock import Mock


def fleet(requests_mock, status=200, result=True, reason=""):
    api, reg = api_with_registry()
    api.addVehicle({"id": 1, "vin": VIN, "display_name": "C"})
    api.storeToken(fleet_token())
    requests_mock.post(
        re.compile(r".*/command/.*"),
        status_code=status,
        json={"response": {"result": result, "reason": reason}},
    )
    return api, reg, api.providers()[1]


def calls(requests_mock, part):
    return [r for r in requests_mock.request_history if part in r.url]


PKCE_TOKEN_URL = "https://auth.tesla.com/oauth2/v3/token"


REDIRECT = "https://twc.example.com/teslaAccount/callback"


ACCESS = fleet_token()


TOKENS = {"access_token": ACCESS, "refresh_token": "R", "expires_in": 28800}


def make_master(**config_overrides):
    """Mock master whose .config carries the FleetAPI login settings.

    Defaults to the PKCE flow (no client secret); pass teslaApiClientSecret to
    exercise the confidential flow.
    """
    cfg = {
        "teslaApiClientID": "my-client-id",
        "teslaApiRedirectUri": REDIRECT,
    }
    cfg.update(config_overrides)

    master = Mock()
    master.config = {"config": cfg, "vehicle": {"teslaAPI": {"enabled": True}}}
    # tokenSyncEnabled() must be falsey or storeToken refuses the token
    master.tokenSyncEnabled.return_value = False
    return master


def login_api(**config_overrides):
    from TWCManager.Vehicle.TeslaAPI import TeslaAPI

    return TeslaAPI(make_master(**config_overrides))


OWNER_ISSUER = "https://auth.tesla.com/oauth2/v3"


OPAQUE_REFRESH = "NA_0123456789abcdef0123456789abcdef"


def owner_refresh_token(**extra):
    """An Owner API refresh token as TeslaMate holds it: a JWT issued by
    auth.tesla.com/oauth2/v3 with the token endpoint as aud, ~90 days."""
    claims = {
        "iss": OWNER_ISSUER,
        "aud": "https://auth.tesla.com/oauth2/v3/token",
        "exp": int(time.time() + 90 * 24 * 60 * 60),
    }
    claims.update(extra)
    return make_jwt(**claims)


def token_response(access):
    return {
        "access_token": access,
        "refresh_token": owner_refresh_token(),
        "expires_in": 28800,
    }


def sync_on(api):
    """Register a TeslaMate stand-in with syncTokens on, which is what makes
    FakeMaster.tokenSyncEnabled() (like TWCMaster's) return True."""

    class TeslaMateStandIn:
        syncTokens = True

    api.master.modules["TeslaMateVehicle"] = TeslaMateStandIn()


def save_settings(api, fields):
    """Post fields to the Settings page handler; returns the request."""
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    handler = CreateHTTPHandlerClass(api.master)
    request = Mock()
    request.fields = fields
    request.getFieldValue = fields.get
    handler.process_save_settings(request)
    return request


VIN = "5YJ3E1EA1KF000001"


def api_with_registry():
    master = FakeMaster()
    master.vehicleRegistry = VehicleRegistry({})
    api = new_api(master=master)
    wire_reads(master.vehicleRegistry, *api.providers())
    return api, master.vehicleRegistry
