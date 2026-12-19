import jwt
import pytest
from tests.unit.teslatokens import AUTH_TOKEN_URL, FLEET_REFRESH_URL
from unittest.mock import Mock


def exp(token):
    return jwt.decode(token, options={"verify_signature": False})["exp"]


def make_teslamate(master, access, registered=True):
    """A TeslaMateVehicle wired to a fake TeslaMate database.

    Built with __new__ so __init__ does not start MQTT or the hourly
    resync Timer. registered=True puts it in master.modules, which is what
    makes master.tokenSyncEnabled() return True.
    """
    from TWCManager.Vehicle.TeslaMateVehicle import TeslaMateVehicle

    tm = TeslaMateVehicle.__new__(TeslaMateVehicle)
    tm.master = master
    tm.syncTokens = True
    tm._TeslaMateVehicle__db_host = "db"
    tm._TeslaMateVehicle__db_name = "teslamate"
    tm._TeslaMateVehicle__db_user = "teslamate"
    tm._TeslaMateVehicle__db_pass = "secret"
    tm.encryption_key = "key"
    tm.rows = {"access": access}
    # The fake database stores plaintext; decryption is the identity.
    tm.decrypt_data = lambda data: data
    if registered:
        master.modules["TeslaMateVehicle"] = tm
    return tm


@pytest.fixture
def fake_db(monkeypatch):
    """Patch psycopg2.connect to return the current tm.rows."""
    import TWCManager.Vehicle.TeslaMateVehicle as tmmod

    state = {"tm": None}

    def connect(**kwargs):
        conn = Mock()
        rows = state["tm"].rows
        conn.cursor.return_value.fetchone.return_value = (rows["access"],)
        return conn

    monkeypatch.setattr(tmmod.psycopg2, "connect", connect)
    return state


@pytest.fixture
def refresh_endpoints(requests_mock):
    """Mock both token endpoints so a refresh attempt is observable."""
    body = {"access_token": "X", "refresh_token": "Y", "expires_in": 28800}
    return [
        requests_mock.post(FLEET_REFRESH_URL, json=body),
        requests_mock.post(AUTH_TOKEN_URL, json=body),
    ]


def master_with_settings(tmp_path, settings, syncTokensConfigured=False):
    """A real TWCMaster with settings.json written, and a TeslaAPI registered.
    Returns (master, api, modules); add to modules to register more.
    syncTokensConfigured puts TeslaMate's syncTokens in the config."""
    import json

    from TWCManager.TWCMaster import TWCMaster
    from TWCManager.Vehicle.TeslaAPI import TeslaAPI

    (tmp_path / "settings.json").write_text(json.dumps(settings))
    config = {
        "config": {
            "settingsPath": str(tmp_path),
            "wiringMaxAmpsAllTWCs": 80,
            "teslaApiClientID": "my-client-id",
        },
        "vehicle": {"teslaAPI": {"enabled": True}},
    }
    if syncTokensConfigured:
        config["vehicle"]["TeslaMate"] = {"enabled": True, "syncTokens": True}
    master = TWCMaster("AB", config)
    # Not new_api(): TWCMaster.modules has its own structure.
    api = TeslaAPI(master)
    modules = {"TeslaAPI": api}
    master.getModuleByName = modules.get
    return master, api, modules
