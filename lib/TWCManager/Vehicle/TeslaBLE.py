import base64
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import functools
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Optional
import re
import signal
import shutil
import subprocess
import threading
import time
from TWCManager.Logging.LoggerFactory import LoggerFactory
from TWCManager.Vehicle.Providers.TeslaBLEProvider import TeslaBLEProvider
from TWCManager.Vehicle.Reconcile import Outcome as O
from TWCManager.Vehicle.Registry.VIN import (
    isWellFormedVIN,
    storedBleStatus,
    vehicleRecordKey,
)
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry

logger = LoggerFactory.get_logger("TeslaBLE", "Vehicle")


def _serialized(method):
    """Hold the instance's BLE lock for the whole call.

    Every tesla-control invocation writes key material to the shared
    pipeName path, runs, and unlinks it. Overlapping invocations delete each
    other's key file and contend for the adapter, so each "write key -> run ->
    unlink" unit must run alone, whatever thread it is called from.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._bleLock:
            return method(self, *args, **kwargs)

    return wrapper


class TeslaBLE:
    binaryPath = None
    commandTimeout = 15
    config = None
    configConfig = None
    isDockerCached = None
    master = None
    _dbus_session_pid = None  # __del__ runs even on a module released in __init__
    pipe = None
    pipeName = "/tmp/ble_data"
    pipeOpen = False  # Track pipe state

    # tesla-control's ErrKeyNotPaired (vehicle-command pkg/protocol/error.go)
    KEY_REFUSED_TEXT = "your public key has not been paired with the vehicle"
    # After a pairing request reaches the car, the owner has this long to
    # tap the key card; a key refusal inside it is expected, not a refusal.
    PAIRING_WINDOW = 600
    # Pause before sendCommand's one retry of a transient failure.
    QUICK_RETRY_DELAY = 2.0
    # tesla-control's -debug log lines ("<time> [info ] Securing connection...");
    # only the error line after them classifies a failure.
    LOG_LINE = re.compile(r"^\S+ \[\w+ ?\] ")
    TRANSIENT_TEXT = ("connection", "timeout", "deadline exceeded")
    # bluetoothctl listens this long per range scan.
    SCAN_SECONDS = 8
    # A request not served in this long no longer shows as "Scanning...".
    SCAN_PENDING_MAX = 120
    # A request for a car scanned (or being scanned) this recently is ignored.
    SCAN_DEBOUNCE = 10
    # A failed scan readiness check is run again after this long.
    SCAN_RECHECK = 600
    # bluetoothctl show output: why no range scan is possible (None: one is)
    SCAN_BLOCKERS = (
        ("No default controller", "no Bluetooth controller visible to bluetoothd"),
        ("Powered: yes", None),
        ("Powered: no", "Bluetooth adapter is powered off or blocked (rfkill)"),
    )
    SILENT = "bluetoothd is not answering"
    # Blockers in the radio itself, which stop tesla-control's pings too
    RADIO_DOWN = frozenset({SCAN_BLOCKERS[0][1], SCAN_BLOCKERS[2][1], SILENT})
    # bluetoothctl output meaning the scan never ran (no adapter, bluetoothd
    # down, discovery refused); compared case-insensitively.
    SCAN_ERROR_TEXT = (
        "no default controller",
        "waiting to connect to bluetoothd",
        "failed to start discovery",
    )
    STATUS_LABELS = {
        "pairing": "Pairing (tap your key card in the car)",
        "paired": "Paired",
        "pairing_failed": "Pairing failed",
        "refused": "Key refused (re-pair)",
    }

    def __init__(self, master):
        self.registry = VehicleRegistry.forMaster(master)
        self._bleLock = threading.Lock()
        # Last pairing attempt per VIN: transient, for the vehicle page.
        self._pairingAttempts = {}
        # Last range scan per VIN: {"inRange", "at"}; transient.
        self._rangeScan = {}
        # VIN -> request time for scans not yet run. Guarded by its own lock,
        # never held while taking _bleLock.
        self._scanRequests = {}
        # VINs the BLE worker is scanning; same lock.
        self._scanInProgress = set()
        self._scanLock = threading.Lock()
        # Why no range scan is possible (None: one is); when last checked
        self._scanBlocked, self._scanCheckAt = "", None
        # How this thread's last _sendCommand_internal failed: .refused on a
        # key refusal, .transient on a timeout or connection error (the only
        # failure sendCommand retries).
        self._failure = threading.local()
        self.master = master
        self.config = self.master.config
        self.configConfig = self.config.get("config", {})
        cfg = self.config.get("vehicle", {}).get("teslaBLE", {}) or {}
        self._enabled = cfg.get("enabled", True)
        if not self._enabled:
            # The loader's own enabled check looks under "Vehicle", not
            # "vehicle", so a disabled module must release itself, or its
            # providers still command and read over BLE
            logger.info("TeslaBLE disabled in config")
            self.master.releaseModule("lib.TWCManager.Vehicle", "TeslaBLE")
            return

        # Load BLE-specific configuration with enhanced defaults
        ble_config = self.configConfig.get("moduleConfiguration", {}).get(
            "TeslaBLE", {}
        )

        # Retry policy is the reconciler's: the maxRetries, retryDelay and
        # circuitBreaker* settings are ignored.
        self.commandTimeout = ble_config.get("commandTimeout", 15)

        # Persistent D-Bus session daemon shared across all tesla-control calls.
        # dbus-launch only spawns a new daemon when DBUS_SESSION_BUS_ADDRESS is
        # absent from the environment. By starting one daemon here and passing its
        # address to every subprocess, we prevent tesla-control's internal
        # dbus-launch from spawning a new daemon on each invocation.
        self._dbus_session_address = None
        self._dbus_session_pid = None
        self._start_dbus_session()

        logger.info(f"BLE module initialized with timeout={self.commandTimeout}s")

        # Clean up any stale pipe file from previous crashes
        self._cleanup_stale_pipe()

        # Determine best binary location
        self.binaryPath = self.configConfig.get(
            "teslaControlPath", os.path.expanduser("~/gobin/tesla-control")
        )

        # Failing this, search system path
        if not self.binaryPath or not os.path.isfile(self.binaryPath):
            self.binaryPath = shutil.which("tesla-control")

        # Check that binary exists and is executable, otherwise unload
        if not self.binaryPath or not os.path.isfile(self.binaryPath):
            logger.error(
                "tesla-control binary not found - BLE module will be disabled. "
                "Set vehicle.teslaBLE.enabled=false in config to suppress this module."
            )
            self.master.releaseModule("lib.TWCManager.Vehicle", "TeslaBLE")
            return
        elif not os.access(self.binaryPath, os.X_OK):
            logger.error(
                f"tesla-control binary at {self.binaryPath} is not executable - "
                "BLE module will be disabled. Check file permissions or set "
                "vehicle.teslaBLE.enabled=false in config to suppress this module."
            )
            self.master.releaseModule("lib.TWCManager.Vehicle", "TeslaBLE")
            return
        else:
            logger.info(f"tesla-control binary found at: {self.binaryPath}")
        self.canScan()  # the readiness check, first on the BLE worker

    def providers(self):
        return [TeslaBLEProvider(self, self.master)]

    def _is_already_satisfied(self, output):
        """Return True if output indicates the car is already in the desired charge state."""
        return self._satisfiedReason(output) is not None

    def _satisfiedReason(self, output):
        """The car's reason word when output says it is already in the
        desired state, else None."""
        if not output:
            return None
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="ignore")
        output_lower = output.lower()
        for reason in (
            "complete",
            "is_charging",
            "charging",
            "requested",
            "disconnected",
            "already_set",
        ):
            if ("car could not execute command: " + reason) in output_lower:
                return reason
        return None

    def parseCommandOutput(self, output):
        """
        Enhanced command output parsing with detailed error categorization.
        Returns True for success, False for failure.
        """
        if not output:
            logger.debug("BLE command returned empty output")
            return False

        # Convert to string if needed
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="ignore")

        # Success indicators
        success_indicators = [
            "Updated session info for DOMAIN_VEHICLE_SECURITY",
            "Command executed successfully",
            "Vehicle responded",
            "Success",
            "ok",
        ]

        output_lower = output.lower()

        # Check for success
        for indicator in success_indicators:
            if indicator.lower() in output_lower:
                logger.debug(f"BLE command success: {indicator}")
                return True

        if self._is_already_satisfied(output):
            logger.debug("BLE command success: already in desired state")
            return True

        error_type = self._errorCategory(output)
        logger.debug(
            f"BLE command failed - Error type: {error_type}, Output: {output[:100]}..."
        )
        return False

    def _errorCategory(self, output):
        """The failure category for command output parseCommandOutput
        rejects; "unknown" when nothing matches."""
        if not output:
            return "unknown"
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="ignore")
        output_lower = output.lower()
        # Categorize errors for detailed logging
        error_indicators = {
            "timeout": ["timeout", "timed out", "no response"],
            "connection": ["connection failed", "unable to connect", "bluetooth error"],
            "authentication": ["authentication failed", "invalid key", "unauthorized"],
            "vehicle_unavailable": [
                "vehicle not found",
                "vehicle offline",
                "not available",
            ],
            "command_failed": ["command failed", "error executing", "operation failed"],
        }
        for category, indicators in error_indicators.items():
            for indicator in indicators:
                if indicator in output_lower:
                    return category
        return "unknown"

    def commandOutcome(self, vin, command, args=None):
        """One command through sendCommand (with its one quick retry),
        classified. Never touches the claim: a key refusal has
        already been recorded through _setBleStatus, which keeps the claim
        inside the pairing window and drops it outside."""
        vin = str(vin).upper()
        self._failure.refused = False
        if args is None:
            output = self.sendCommand(vin, command)
        else:
            output = self.sendCommand(vin, command, args)
        return self._classify(vin, output)

    def _classify(self, vin, output):
        if getattr(self._failure, "refused", False):
            if self._inPairingWindow(vin):
                # The owner has not tapped the key card yet: the claim is
                # kept, and the next try may prove the key
                return O.Outcome(O.ERROR, "pairing")
            return O.Outcome(O.REFUSED, "key")
        if self._storedStatus(vin)["status"] == "refused":
            return O.Outcome(O.REFUSED, "key")
        if output is None:
            return O.Outcome(O.UNREACHABLE, "no reply")
        reason = self._satisfiedReason(output)
        if reason is not None:
            return O.Outcome(O.SATISFIED, reason)
        if self.parseCommandOutput(output):
            return O.Outcome(O.DONE)
        return O.Outcome(O.ERROR, self._errorCategory(output))

    @_serialized
    def peerWithVehicle(self, vin):
        """
        Pair with a vehicle using BLE key exchange.
        Returns True on success, False on failure.
        """
        if not isinstance(vin, str) or not isWellFormedVIN(vin):
            logger.error("BLE pairing refused: not a well-formed VIN")
            return False
        vin = self._settingsKey(vin)
        success = False
        reason = "Pairing request failed"
        try:
            logger.info(f"Initiating BLE pairing with vehicle {vin}")

            if (
                not self.binaryPath
                or not os.path.isfile(self.binaryPath)
                or not os.access(self.binaryPath, os.X_OK)
            ):
                logger.error(
                    "tesla-control binary not available or not executable for pairing"
                )
                reason = "tesla-control is not available"
                return False

            # Send public key before pairing
            if not self.sendPublicKey(vin):
                logger.error(f"Failed to send public key for pairing with {vin}")
                reason = "Could not prepare the public key"
                return False

            command_string = [
                self.binaryPath,
                "-debug",
                "-ble",
                "-vin",
                vin,
                "add-key-request",
                self.pipeName,
                "owner",
                "cloud_key",
            ]

            # Use improved timeout handling (pairing takes longer)
            stdout, stderr, return_code = self._run_command_with_timeout(
                command_string,
                timeout=30,  # Pairing can take longer
                use_process_group=True,
            )

            if stdout is None and stderr is None:
                logger.error(f"BLE pairing with {vin} timed out or failed")
                reason = "Pairing request timed out; is the car in range?"
                return False

            # Check both stdout and stderr for pairing result
            output = (stderr.decode("utf-8") if stderr else "") + (
                stdout.decode("utf-8") if stdout else ""
            )
            # tesla-control exits 0 once the car has taken the add-key request.
            # parseCommandOutput would match "ok" in -debug's "OAuth token"
            # line, so every attempt looked sent.
            success = return_code == 0 and "Sent add-key request" in output

            logger.info(f"BLE pairing with {vin}: {'success' if success else 'failed'}")
            if not success:
                logger.debug(f"Pairing output: {output[:200]}...")
                reason = "The car did not accept the pairing request"

            return success

        except Exception as e:
            logger.error(f"peerWithVehicle exception for {vin}: {type(e).__name__}")
            success = False
            return False
        finally:
            # Always ensure pipe is closed after pairing attempt
            self._ensure_pipe_closed()
            self._safeNote(self._notePairingResult, vin, success, reason)

    def sendCommand(self, vin, command, args=None):
        """Run one tesla-control command: its output, or None on failure.

        A transient failure (timeout, or a connection error) is retried once
        after QUICK_RETRY_DELAY, outside the BLE lock; anything else is
        reported at once. All other retry policy is the reconciler's."""
        output = self._sendCommand_internal(vin, command, args)
        if output is None and getattr(self._failure, "transient", False):
            logger.info(f"BLE command '{command}' to {vin} failed; retrying once")
            time.sleep(self.QUICK_RETRY_DELAY)
            output = self._sendCommand_internal(vin, command, args)
        return output

    @_serialized
    def _sendCommand_internal(self, vin, command, args=None):
        """One tesla-control run. Returns command output string or None on
        failure, recording in self._failure how it failed."""
        self._failure.transient = False
        try:
            # Validate inputs
            if not vin or not command:
                logger.error("sendCommand called with invalid vin or command")
                return None
            vin = self._settingsKey(vin)

            if (
                not self.binaryPath
                or not os.path.isfile(self.binaryPath)
                or not os.access(self.binaryPath, os.X_OK)
            ):
                logger.error("tesla-control binary not available or not executable")
                return None

            # Check if vehicle exists in settings
            if not self.master.settings.get("Vehicles", {}).get(vin):
                logger.error(f"Vehicle {vin} not found in settings")
                return None

            logger.debug(
                f"BLE sendCommand: {command} to {vin}"
                + (f" with args {args}" if args else "")
            )

            # Send private key before command
            if not self.sendPrivateKey(vin):
                logger.warning(
                    f"Failed to send private key for {vin}, proceeding anyway"
                )

            command_string = [
                self.binaryPath,
                "-debug",
                "-ble",
                "-vin",
                vin,
                "-key-file",
                self.pipeName,
                command,
            ]
            if args:
                command_string.append(str(args))

            # Use improved timeout handling with process group management
            stdout, stderr, return_code = self._run_command_with_timeout(
                command_string, timeout=self.commandTimeout, use_process_group=True
            )

            if stdout is None and stderr is None:
                logger.debug(f"BLE command '{command}' timed out or failed")
                self._failure.transient = True
                return None

            # Check if process was killed due to timeout
            if return_code == -9:  # SIGKILL
                logger.warning(
                    f"BLE command '{command}' timed out after {self.commandTimeout}s"
                )
                self._failure.transient = True
                return None
            output = stderr.decode("utf-8") if stderr else ""

            if return_code != 0:
                if self._is_already_satisfied(output):
                    # Car rejected the command because it's already in the
                    # desired state. That's a success, not something to
                    # retry - retrying would just get the same rejection.
                    logger.debug(
                        f"BLE command '{command}' already satisfied: {output[:200]}"
                    )
                    # The car executed and answered a signed command.
                    self._safeNote(self._noteBleProof, vin)
                    return output

                # The -debug output carries session detail: DEBUG only
                logger.warning(
                    f"BLE command '{command}' failed with return code "
                    f"{return_code}: {self._errorCategory(output)}"
                )
                logger.debug(f"BLE command '{command}' error output: {output[:200]}")
                if self._isKeyRefusal(output):
                    self._failure.refused = True
                    self._safeNote(self._noteBleRefusal, vin, output)
                else:
                    errors = [
                        line
                        for line in output.lower().splitlines()
                        if line.strip() and not self.LOG_LINE.match(line)
                    ]
                    last = errors[-1] if errors else ""
                    self._failure.transient = any(
                        t in last for t in self.TRANSIENT_TEXT
                    )
                return None

            logger.debug(
                f"BLE command output: {output[:200]}..."
                if len(output) > 200
                else output
            )
            self._safeNote(self._noteBleProof, vin)
            return output or "ok"

        except Exception as e:
            logger.error(f"sendCommand exception: {type(e).__name__}")
            return None
        finally:
            # Always ensure pipe is closed after command
            self._ensure_pipe_closed()

    def scanForVehicles(self):
        # This function allows other modules to prompt us to connect to BLE
        # vehicles.

        # Ensure we have a Private Key defined for each known vehicle
        if self.master.settings.get("Vehicles", None):
            for vehicle in list(self.master.settings["Vehicles"].keys()):
                if not "privKey" in self.master.settings["Vehicles"][vehicle]:
                    logger.log(
                        logging.INFO2,
                        "Vehicle "
                        + str(vehicle)
                        + " has no Private Key defined for BLE. Creating one.",
                    )
                    private_key = ec.generate_private_key(
                        ec.SECP256R1(), default_backend()
                    )
                    with self.master.settingsLock:
                        self.master.settings["Vehicles"][vehicle]["privKey"] = (
                            base64.b64encode(
                                private_key.private_bytes(
                                    serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption(),
                                )
                            ).decode()
                        )
                        public_key = private_key.public_key()
                        self.master.settings["Vehicles"][vehicle]["pubKey"] = (
                            base64.b64encode(
                                public_key.public_bytes(
                                    serialization.Encoding.X962,
                                    serialization.PublicFormat.UncompressedPoint,
                                )
                            ).decode()
                        )
                        self.master.settings["Vehicles"][vehicle]["pubKeyPEM"] = (
                            base64.b64encode(
                                public_key.public_bytes(
                                    serialization.Encoding.PEM,
                                    serialization.PublicFormat.SubjectPublicKeyInfo,
                                )
                            ).decode()
                        )
                    self.master.queue_background_task({"cmd": "saveSettings"})
        else:
            logger.log(logging.INFO2, "No known vehicles.")

    def wakeVehicle(self, vin):
        """
        Wake a vehicle from sleep mode.
        Returns True on success, False on failure.
        """
        try:
            logger.debug(f"Waking vehicle {vin}")

            ret = self.sendCommand(vin, "wake")
            if ret is None:
                logger.debug(f"Failed to send wake command to {vin}")
                return False

            success = self.parseCommandOutput(ret)
            logger.debug(f"Wake {vin}: {'success' if success else 'failed'}")
            return success

        except Exception as e:
            logger.error(f"wakeVehicle exception for {vin}: {type(e).__name__}")
            return False

    def _extract_enum_value(self, val):
        """Extract string key from Tesla protobuf enum format like {"Charging": {}}."""
        if isinstance(val, dict) and val:
            return next(iter(val))
        return val

    def _parse_proto_timestamp(self, val):
        """Parse a protobuf Timestamp ({"seconds":…} or bare number) to Unix epoch."""
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, dict):
            return float(val.get("seconds", 0)) or None
        return None

    @_serialized
    def _tool(self, vin, *args):
        """(stdout, stderr, rc) of one tesla-control run; None if it cannot run."""
        if not self.binaryPath or not os.path.isfile(self.binaryPath):
            return None
        vin = self._settingsKey(vin)
        command = [self.binaryPath, "-ble", "-vin", vin]
        # VCSEC answers body-controller-state unauthenticated, so any car
        # in range can be checked without a key
        if args != ("body-controller-state",):
            if not self.master.settings.get("Vehicles", {}).get(vin):
                return None
            self.sendPrivateKey(vin)
            command += ["-key-file", self.pipeName]
        elif not isinstance(vin, str) or not isWellFormedVIN(vin):
            return None
        try:
            return self._run_command_with_timeout(
                command + list(args), timeout=self.commandTimeout
            )
        finally:
            self._ensure_pipe_closed()

    def _fetch_state_json(self, vin, state_type):
        """Run `tesla-control state STATE_TYPE` and return parsed JSON dict, or None."""
        ran, vin = self._tool(vin, "state", state_type), self._settingsKey(vin)
        if ran is None:
            return None
        stdout, stderr, return_code = ran
        if stdout is None or return_code != 0:
            logger.debug(f"BLE state {state_type} failed for {vin} (rc={return_code})")
            if stderr:
                self._safeNote(
                    self._noteBleRefusal, vin, stderr.decode("utf-8", errors="ignore")
                )
            return None
        try:
            state = json.loads(stdout.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as e:
            logger.debug(f"BLE state {state_type} JSON parse error for {vin}: {e}")
            return None
        self._safeNote(self._noteBleProof, vin)
        return state

    def _runPing(self, vin, scan):
        """True: VCSEC answered (it does asleep). Without an answer the range
        scan, if asked for, decides, so only a scan that ran and missed the
        car is False."""
        ran = self._tool(vin, "body-controller-state")
        if ran is not None and ran[2] == 0:
            self._safeNote(self._noteSleep, vin, ran[0])
            return True
        return self.scanForVehicleInRange(vin) if ran and scan else None

    def _noteSleep(self, vin, out):
        # VEHICLE_SLEEP_STATUS_ASLEEP or _AWAKE is the car's state; the door
        # is reported only while awake, so its absence says nothing
        out, v = json.loads(out), self.registry.get(vin)
        status = str(out.get("vehicleSleepStatus")).rpartition("_")[2]
        state = {"ASLEEP": "asleep", "AWAKE": "online"}.get(status)
        if state is not None:
            v.observe("state", state, "TeslaBLE")
        door = (out.get("closureStatuses") or {}).get("chargePort")
        door = {"CLOSURESTATE_OPEN": True, "CLOSURESTATE_CLOSED": False}.get(door)
        if door is not None:
            v.observe("chargePortOpen", door, "TeslaBLE")

    def ping(self, vin, scan=True) -> Optional[bool]:
        """The sleep-safe range check. True answered; False a range scan ran
        and missed the car; None (False with scan) no answer, no scan."""
        answer = self._runPing(vin, scan)
        v = self.registry.get(vin)
        if v is not None and answer is not None:
            self._safeNote(v.observe, "bleReach", answer, "TeslaBLE", None, answer)
        return answer is True if scan else answer

    def get_charge_state(self, vin):
        """Fetch charge state via BLE. Returns normalized dict or None on failure."""
        raw = self._fetch_state_json(vin, "charge")
        if raw is None:
            return None
        cs = raw.get("chargeState")
        if not cs:
            logger.debug(f"BLE state charge: no chargeState in response for {vin}")
            return None
        # The car counts minutes; the registry, like every other source, hours
        minutes = cs.get("minutesToFullCharge")
        return {
            "batteryLevel": cs.get("batteryLevel"),
            "chargeLimit": cs.get("chargeLimitSoc"),
            "chargingState": self._extract_enum_value(cs.get("chargingState")),
            "availableCurrent": cs.get("chargerPilotCurrent"),
            "chargeCurrentRequestMax": cs.get("chargeCurrentRequestMax"),
            "chargeCurrentRequest": cs.get("chargeCurrentRequest"),
            "actualCurrent": cs.get("chargerActualCurrent"),
            "voltage": cs.get("chargerVoltage"),
            "phases": cs.get("chargerPhases"),
            "scheduledChargingPending": cs.get("scheduledChargingPending"),
            "timeToFullCharge": None if minutes is None else minutes / 60,
            "chargeEnergyAdded": cs.get("chargeEnergyAdded"),
        }

    def get_location_state(self, vin):
        """Fetch location state via BLE. Returns normalized dict or None on failure."""
        raw = self._fetch_state_json(vin, "location")
        if raw is None:
            return None
        ls = raw.get("locationState")
        if not ls:
            logger.debug(f"BLE state location: no locationState in response for {vin}")
            return None
        return {
            "latitude": ls.get("latitude"),
            "longitude": ls.get("longitude"),
            "heading": ls.get("heading"),
            "gpsAsOf": self._parse_proto_timestamp(ls.get("gpsAsOf")),
        }

    def _start_dbus_session(self):
        """Start a single persistent D-Bus session daemon for this module instance.

        Parses the output of dbus-launch --sh-syntax to obtain the bus address
        and daemon PID, then stores them for use by all subprocess invocations.
        If dbus-launch is unavailable the module continues without a managed
        session (tesla-control will still work, but may still accumulate daemons).
        """
        dbus_launch = shutil.which("dbus-launch")
        if not dbus_launch:
            logger.debug(
                "dbus-launch not found; skipping persistent D-Bus session setup"
            )
            return
        try:
            result = subprocess.run(
                [dbus_launch, "--sh-syntax"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5,
            )
            for line in result.stdout.decode(errors="replace").splitlines():
                line = line.strip().rstrip(";")
                if line.startswith("DBUS_SESSION_BUS_ADDRESS="):
                    self._dbus_session_address = line.split("=", 1)[1].strip("'\"")
                elif line.startswith("DBUS_SESSION_BUS_PID="):
                    try:
                        self._dbus_session_pid = int(line.split("=", 1)[1].strip("'\""))
                    except ValueError:
                        pass
            if self._dbus_session_address:
                logger.debug(
                    f"D-Bus session started (PID {self._dbus_session_pid}): "
                    f"{self._dbus_session_address}"
                )
            else:
                logger.warning(
                    "dbus-launch ran but produced no DBUS_SESSION_BUS_ADDRESS"
                )
        except Exception as e:
            logger.warning(f"Could not start persistent D-Bus session: {e}")

    def _stop_dbus_session(self):
        """Terminate the persistent D-Bus session daemon started by this module."""
        if self._dbus_session_pid:
            try:
                os.kill(self._dbus_session_pid, signal.SIGTERM)
                logger.debug(
                    f"Terminated D-Bus session daemon PID {self._dbus_session_pid}"
                )
            except (ProcessLookupError, PermissionError):
                pass
            self._dbus_session_pid = None
            self._dbus_session_address = None

    def _run_command_with_timeout(
        self, command_string, timeout, use_process_group=True
    ):
        """
        Run a command with proper timeout handling and process group management.

        Args:
            command_string: List of command arguments
            timeout: Timeout in seconds
            use_process_group: Run it in its own process group, killed whole
                on a timeout

        Returns:
            Tuple of (stdout, stderr, return_code) or (None, None, None) on timeout
        """
        try:
            if self.isDocker() and command_string[0] == self.binaryPath:
                # tesla-control opens the adapter in the host's network
                # namespace; each word is its own argument (no shell).
                # bluetoothctl needs none (it talks D-Bus)
                command_string = ["nsenter", "--net=/rootns/net"] + command_string
            preexec_fn = None
            if use_process_group:
                # The timeout kills the child's whole group, which must not
                # be TWCManager's own
                preexec_fn = os.setsid

            logger.debug(
                f"Running command with {timeout}s timeout: {' '.join(command_string[:3])}..."
            )

            # Pass the persistent D-Bus session address so that tesla-control's
            # internal dbus-launch sees DBUS_SESSION_BUS_ADDRESS already set and
            # skips spawning a new daemon.
            env = os.environ.copy()
            if self._dbus_session_address:
                env["DBUS_SESSION_BUS_ADDRESS"] = self._dbus_session_address

            result = subprocess.Popen(
                command_string,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                preexec_fn=preexec_fn,
                env=env,
            )

            try:
                # Use communicate with timeout
                stdout, stderr = result.communicate(timeout=timeout)
                return_code = result.returncode

                logger.debug(f"Command completed with return code {return_code}")
                return stdout, stderr, return_code

            except subprocess.TimeoutExpired:
                # Process timed out, kill it
                logger.warning(
                    f"Command timed out after {timeout}s, terminating process {result.pid}"
                )

                try:
                    # Try to kill the process group
                    if use_process_group:
                        pgid = os.getpgid(result.pid)
                        logger.debug(f"Killing process group {pgid}")
                        os.killpg(pgid, signal.SIGTERM)
                        time.sleep(0.5)

                        # Check if still alive
                        if result.poll() is None:
                            logger.warning(
                                f"Process group {pgid} didn't respond to SIGTERM, using SIGKILL"
                            )
                            os.killpg(pgid, signal.SIGKILL)
                    else:
                        # Fallback: kill just the process
                        result.terminate()
                        time.sleep(0.5)
                        if result.poll() is None:
                            result.kill()

                    # Wait for process to actually die
                    result.wait(timeout=1.0)
                except Exception as e:
                    logger.error(f"Error terminating process: {e}")

                return None, None, None

        except Exception as e:
            logger.error(f"Error running command: {type(e).__name__}")
            return None, None, None

    def _cleanup_stale_pipe(self):
        """Clean up any stale pipe file from previous crashes."""
        try:
            if os.path.exists(self.pipeName):
                os.unlink(self.pipeName)
                logger.debug(f"Cleaned up stale pipe file: {self.pipeName}")
        except Exception as e:
            logger.warning(f"Failed to clean up stale pipe file: {e}")

    def _ensure_pipe_closed(self):
        """Safely close pipe if it's open, tracking state."""
        if self.pipeOpen and self.pipe is not None:
            try:
                self.pipe.close()
                self.pipeOpen = False
                logger.debug("Pipe closed successfully")
            except Exception as e:
                logger.warning(f"Error closing pipe: {e}")
                self.pipeOpen = False

        # Always try to clean up the file
        try:
            if os.path.exists(self.pipeName):
                os.unlink(self.pipeName)
        except Exception as e:
            logger.debug(f"Could not remove pipe file: {e}")

    def openFile(self):
        """Open output file for passing data to tesla-control with error handling."""
        try:
            # Ensure any previous pipe is closed
            if self.pipeOpen:
                self._ensure_pipe_closed()

            # Open new pipe file with buffering disabled
            self.pipe = open(self.pipeName, "wb", 0)
            self.pipeOpen = True
            logger.debug(f"Pipe opened successfully: {self.pipeName}")
        except Exception as e:
            logger.error(f"Failed to open pipe file: {e}")
            self.pipe = None
            self.pipeOpen = False
            raise

    def sendPublicKey(self, vin):
        """Send public key to vehicle via pipe with error handling."""
        try:
            if vin not in self.master.settings.get("Vehicles", {}):
                logger.error(f"Vehicle {vin} not found in settings")
                return False

            if "pubKeyPEM" not in self.master.settings["Vehicles"][vin]:
                logger.error(f"Vehicle {vin} has no pubKeyPEM defined")
                return False

            self.openFile()
            if not self.pipeOpen or self.pipe is None:
                logger.error("Failed to open pipe for public key transmission")
                return False

            self.pipe.write(
                base64.b64decode(self.master.settings["Vehicles"][vin]["pubKeyPEM"]),
            )
            self.pipe.flush()  # Ensure data is written
            logger.debug(f"Public key sent for vehicle {vin}")
            return True
        except Exception as e:
            logger.error(f"Error sending public key for {vin}: {type(e).__name__}")
            return False
        # NOTE: Do NOT close pipe here - it needs to stay open for tesla-control to read

    def sendPrivateKey(self, vin):
        """Send private key to vehicle via pipe with error handling."""
        try:
            if vin not in self.master.settings.get("Vehicles", {}):
                logger.error(f"Vehicle {vin} not found in settings")
                return False

            if "privKey" not in self.master.settings["Vehicles"][vin]:
                logger.debug(f"Vehicle {vin} has no privKey defined, skipping")
                return True  # Not an error, just skip

            self.openFile()
            if not self.pipeOpen or self.pipe is None:
                logger.error("Failed to open pipe for private key transmission")
                return False

            self.pipe.write(
                base64.b64decode(self.master.settings["Vehicles"][vin]["privKey"]),
            )
            self.pipe.flush()  # Ensure data is written
            logger.debug(f"Private key sent for vehicle {vin}")
            return True
        except Exception as e:
            logger.error(f"Error sending private key for {vin}: {type(e).__name__}")
            return False
        # NOTE: Do NOT close pipe here - it needs to stay open for tesla-control to read

    def enabled(self) -> bool:
        return self._enabled

    def updateSettings(self):
        # Called by TWCMaster when settings are read/updated
        self.scanForVehicles()
        self._claimKeyedVehicles()
        return True

    # BLE pairing status and registry claims
    #
    # settings["Vehicles"][vin]["ble"] = {"status": ..., "since": epoch,
    # "scan": {"inRange": ..., "at": epoch}}
    # with status one of pairing, paired, pairing_failed, refused. A key is
    # proven when the car accepts a command or answers a state read signed
    # with it; tesla-control's ErrKeyNotPaired text means the car dropped it.
    # Lock order: _bleLock (callers may hold it) -> settingsLock -> registry
    # and vehicle locks, which are only taken after settingsLock is released.

    def _safeNote(self, fn, *args):
        # Status bookkeeping must never turn a command result into a failure.
        try:
            fn(*args)
        except Exception as e:
            logger.debug(f"BLE status update failed: {type(e).__name__}")

    def _settingsKey(self, vin):
        """The settings["Vehicles"] key for this VIN; upper case for a VIN not
        stored yet."""
        if not isinstance(vin, str):
            return vin
        with self.master.settingsLock:
            key = vehicleRecordKey(self.master.settings.get("Vehicles") or {}, vin)
        return key or vin.upper()

    def _storedStatus(self, vin):
        with self.master.settingsLock:
            return storedBleStatus(self.master.settings.get("Vehicles") or {}, vin)

    def bleStatus(self, vin):
        """Pairing status for the vehicle page.

        status/since are the persisted pairing state; label is what the
        page shows: the pairing state when there is one, otherwise the last
        range scan's result ("Range unknown" before any scan, when no scan
        is possible, or when the last scan gave no answer)."""
        st = self._storedStatus(vin)
        rng = self.rangeStatus(vin)
        now = time.time()
        canScan = self.canScan()
        label = self.STATUS_LABELS.get(st["status"])
        if label is None:
            if rng["inRange"] is True:
                label = "In range (not paired)"
            elif rng["inRange"] is False:
                label = "Not in range"
            else:
                label = "Range unknown"
        since = st["since"]
        attempt = self.blePairingAttempt(vin)
        if attempt and isinstance(attempt.get("at"), (int, float)):
            attempt["age"] = max(0.0, now - attempt["at"])
        st.update(
            {
                "label": label,
                "sinceAge": (
                    max(0.0, now - since) if isinstance(since, (int, float)) else None
                ),
                "inRange": rng["inRange"],
                "scannedAt": rng["at"],
                "lastScanAge": (
                    max(0.0, now - rng["at"]) if rng["at"] is not None else None
                ),
                "scanPending": rng["pending"],
                "canScan": canScan,
                "scanBlocked": self._scanBlocked,
                "attempt": attempt,
            }
        )
        return st

    # Range scan
    #
    # tesla-control has no scan subcommand; the car advertises the local
    # name bleLocalName(vin), which BlueZ's bluetoothctl reports while
    # scanning. Scans share the adapter with tesla-control, so they run
    # under _bleLock (the background task's and the ping's alike); the HTTP
    # thread only queues a request.

    @staticmethod
    def bleLocalName(vin):
        # vehicle-command pkg/connector/ble VehicleLocalName
        digest = hashlib.sha1(vin.upper().encode("ascii")).hexdigest()
        return "S" + digest[:16] + "C"

    def canScan(self):
        # Cached, so cheap on the control tick; a check due runs on the worker
        with self._scanLock:
            at, blocked = self._scanCheckAt, self._scanBlocked
            due = (
                at is None
                or blocked is not None
                and time.time() - at >= self.SCAN_RECHECK
            )
            if due:
                self._scanCheckAt = time.time()
        if due:
            self.master.reconciler.submitJob("radio", "check", self._checkScan)
        return blocked is None

    def radioUp(self):
        # Whether pings can run: a missing or unreachable bluetoothctl stops
        # only scans
        self.canScan()
        return self._scanBlocked not in self.RADIO_DOWN

    def _checkScan(self):
        # bluetoothctl reaches bluetoothd over D-Bus (in Docker, the host's
        # through the mounted /run/dbus), so it needs no nsenter
        if not shutil.which("bluetoothctl"):
            reason = "bluetoothctl not installed (install the bluez package)"
        else:
            out, err, _ = self._run_command_with_timeout(["bluetoothctl", "show"], 5)
            text = self._stripAnsi(out) + self._stripAnsi(err)
            silent = (
                "bluetoothctl cannot reach the host's bluetoothd (mount /run/dbus"
                " and set DBUS_SYSTEM_BUS_ADDRESS)"
                if self.isDocker()
                else self.SILENT
            )
            reason = next((r for t, r in self.SCAN_BLOCKERS if t in text), silent)
        with self._scanLock:
            self._scanBlocked, was = reason, self._scanBlocked
        if reason and reason != was:
            how = "the Tesla API" if reason in self.RADIO_DOWN else "pings alone"
            logger.warning(
                "BLE range scans unavailable: %s; cars watched by %s", reason, how
            )
        elif reason is None and was:
            logger.info("BLE range scans available again")

    @_serialized
    def scanForVehicleInRange(self, vins):
        """Scan for the advertisements of vins, one VIN or several; the radio
        hears every car, so a registry car not asked for is recorded when
        heard, never as missed. True if an asked car is in range, False if
        none is, or None when no scan is possible (see canScan)
        or it gave no answer (timed out, failed, or BlueZ reported an error)."""
        vins = [vins] if isinstance(vins, str) else vins
        asked = {v.upper() for v in vins if isinstance(v, str) and isWellFormedVIN(v)}
        if self._scanBlocked == "" and asked:
            self._checkScan()  # unchecked yet: this is the worker, check now
        if not asked or not self.canScan():
            return None
        stdout, stderr, code = self._run_command_with_timeout(
            ["bluetoothctl", "--timeout", str(self.SCAN_SECONDS), "scan", "on"],
            timeout=self.SCAN_SECONDS + 4,
        )
        # [DEL] lines report BlueZ forgetting a device it no longer hears;
        # they carry the cached name and address, so they say nothing here.
        lines = [
            line
            for line in self._stripAnsi(stdout).splitlines()
            if not line.lstrip().startswith("[DEL]")
        ]
        output = "\n".join(lines)
        cars = {v.vin for v in self.registry.vehicles() if isWellFormedVIN(v.vin)}
        names = {vin: self.bleLocalName(vin) for vin in asked | cars}
        found = {vin for vin, name in names.items() if name in output}
        failure = None
        if stdout is None:
            failure = "timed out"
        if not asked <= found and failure is None:
            errors = (output + "\n" + self._stripAnsi(stderr)).lower()
            if any(text in errors for text in self.SCAN_ERROR_TEXT):
                failure = "bluetoothctl reported an error"
            elif code != 0:
                # A match above wins whatever the exit code; without one, a
                # failed run says nothing about the car.
                failure = f"bluetoothctl exited {code}"
        if failure in ("timed out", "bluetoothctl reported an error"):
            with self._scanLock:
                self._scanCheckAt = None  # the adapter or bluetoothd may have gone
        heard = self._heardAddresses(lines) if asked - found else None
        if heard and failure is None:
            # BlueZ prints a device's name only when it learns it; a car it
            # already holds shows up by address alone, so look up an asked
            # car's address (another car out of range is the usual case).
            known = self._bluezAddresses()
            if known is None:
                failure = "device lookup failed"
            else:
                found |= {c for c, n in names.items() if heard & known.get(n, set())}
        for vin in sorted(names):
            hit = vin in found
            if failure is not None and vin in asked and not hit:
                self._noteScan(vin, None)
                logger.warning(f"BLE scan for {vin}: range unknown ({failure})")
            elif vin in asked or hit:
                self._noteScan(vin, hit)
                logger.info(f"BLE scan for {vin}: {'in' if hit else 'not in'} range")
                v = self.registry.get(vin)
                # A hit heard the car advertising here; a miss says nothing new
                if v is not None:
                    self._safeNote(v.observe, "bleReach", hit, "TeslaBLE", None, hit)
        return True if asked & found else None if failure else False

    @staticmethod
    def _stripAnsi(data):
        return re.sub(r"\x1b\[[0-9;]*m", "", (data or b"").decode("utf-8", "replace"))

    # Lines that mean BlueZ heard a device during this scan: a new device, or
    # a fresh numeric RSSI ("RSSI: -60" or "RSSI: 0xffffffb2 (-78)"). Not
    # "RSSI is nil", "Connected: no" and the like, which a device that is not
    # advertising can produce.
    _HEARD_RE = re.compile(
        r"\[(?:NEW\] Device ([0-9A-Fa-f:]{17})\b"
        r"|CHG\] Device ([0-9A-Fa-f:]{17}) RSSI: (?:0x[0-9A-Fa-f]+|-?\d+))"
    )

    def _heardAddresses(self, lines):
        macs = set()
        for line in lines:
            m = self._HEARD_RE.search(line)
            if m:
                macs.add((m.group(1) or m.group(2)).upper())
        return macs

    def _bluezAddresses(self):
        """The addresses BlueZ holds under each local name, or None when
        bluetoothctl did not answer or failed (its output is then no list)."""
        stdout, stderr, code = self._run_command_with_timeout(
            ["bluetoothctl", "devices"], timeout=5, use_process_group=True
        )
        if stdout is None or code != 0:
            return None
        macs = {}
        for line in self._stripAnsi(stdout).splitlines():
            parts = line.strip().split(" ", 2)
            if len(parts) == 3 and parts[0] == "Device":
                macs.setdefault(parts[2].strip(), set()).add(parts[1].upper())
        return macs

    def _noteScan(self, vin, inRange):
        # Also kept in the car's ble record, so a restart has it
        scan = self._rangeScan[vin] = {"inRange": inRange, "at": time.time()}
        with self.master.settingsLock:
            vehicles = self.master.settings.get("Vehicles") or {}
            rec = vehicles.get(vehicleRecordKey(vehicles, vin))
            if isinstance(rec, dict):
                if not isinstance(rec.get("ble"), dict):
                    rec["ble"] = {}
                rec["ble"]["scan"] = dict(scan)
        if isinstance(rec, dict):
            self.master.queue_background_task({"cmd": "saveSettings"})

    def rangeStatus(self, vin):
        vin = vin.upper() if isinstance(vin, str) else vin
        scan = self._rangeScan.get(vin)
        if scan is None:
            with self.master.settingsLock:
                vehicles = self.master.settings.get("Vehicles") or {}
                rec = vehicles.get(vehicleRecordKey(vehicles, vin))
                ble = rec.get("ble") if isinstance(rec, dict) else None
            scan = ble.get("scan") if isinstance(ble, dict) else None
        scan = scan or {}
        with self._scanLock:
            requested = self._scanRequests.get(vin)
            scanning = vin in self._scanInProgress
        pending = scanning or (
            requested is not None and time.time() - requested < self.SCAN_PENDING_MAX
        )
        return {
            "inRange": scan.get("inRange"),
            "at": scan.get("at"),
            "pending": pending,
        }

    def requestRangeScan(self, vin):
        """Queue a range scan on the BLE worker; safe from any thread. Ignored
        for a car being scanned or scanned in the last SCAN_DEBOUNCE s."""
        if not isinstance(vin, str) or not isWellFormedVIN(vin):
            return
        vin = vin.upper()
        last = self.rangeStatus(vin)["at"]
        with self._scanLock:
            if vin in self._scanInProgress:
                return
            if last is not None and time.time() - last < self.SCAN_DEBOUNCE:
                return
            self._scanRequests[vin] = time.time()
        # One job for the radio: its scan answers every car asked for by then
        if not self.master.reconciler.submitJob("radio", "scan", self._scanRequested):
            # The worker has stopped: nothing will scan, so show none pending
            with self._scanLock:
                self._scanRequests.pop(vin, None)
            logger.warning(
                "BLE scan for %s not queued: the BLE worker has stopped", vin
            )

    def _scanRequested(self):
        # The BLE worker's job: one scan, then the page stops showing it
        with self._scanLock:
            vins = set(self._scanRequests)
            self._scanRequests.clear()
            # Same critical section: a VIN is never in neither map.
            self._scanInProgress |= vins
        try:
            return self.scanForVehicleInRange(vins)
        finally:
            with self._scanLock:
                self._scanInProgress -= vins

    def blePairingAttempt(self, vin):
        """The last pairing attempt this run: {"ok", "at", "message"}, or None.

        Transient: a failed re-pair of a paired car is reported here, not as
        its status."""
        if not isinstance(vin, str):
            return None
        attempt = self._pairingAttempts.get(vin.upper())
        return dict(attempt) if attempt else None

    def _isKeyRefusal(self, output):
        return bool(output) and self.KEY_REFUSED_TEXT in output.lower()

    def _setBleStatus(self, vin, status, pairingSent=None):
        if not isinstance(vin, str) or not isWellFormedVIN(vin):
            return
        vin = self._settingsKey(vin)
        now = time.time()
        with self.master.settingsLock:
            vehicles = self.master.settings.setdefault("Vehicles", {})
            rec = vehicles.get(vin)
            if not isinstance(rec, dict):
                if status == "pairing_failed":
                    # A failed request for a VIN we hold nothing for (the
                    # key could not even be prepared) is no reason to start
                    # a record; the attempt is still shown on the page.
                    return
                rec = vehicles[vin] = {
                    "chargeSessions": 0,
                    "startkWh": 0,
                    "totalkWh": 0,
                }
            old = rec.get("ble") if isinstance(rec.get("ble"), dict) else {}
            ble = {**old, "status": status, "since": now}
            if old.get("status") == status and old.get("since"):
                ble["since"] = old["since"]
            sent = pairingSent if pairingSent is not None else old.get("pairingSent")
            if sent is not None:
                ble["pairingSent"] = sent
            rec["ble"] = ble
        self.master.queue_background_task({"cmd": "saveSettings"})

        if status in ("paired", "pairing"):
            try:
                v = self.registry.getOrCreate(vin, "TeslaBLE")
            except ValueError:
                return
            if status == "paired":
                v.claim("TeslaBLE", True, "paired")
            else:
                self._claimUnproven(v)
        elif status == "refused":
            v = self.registry.get(vin)
            if v is not None:
                v.dropClaim("TeslaBLE")
        # pairing_failed leaves any claim as it was: a request that did not
        # reach the car says nothing about the key the car already holds.

    def _claimUnproven(self, v):
        # BLE is still tried, the car is not managed, and the claim does not
        # keep an unseen car in the registry past the forget window.
        v.claim("TeslaBLE", False, "unproven", keepsAlive=False)

    def _noteBleProof(self, vin):
        # An answered exchange: the car is in range
        v = self.registry.get(vin)
        if v is not None:
            v.observe("bleReach", True, "TeslaBLE")
        if self._storedStatus(vin)["status"] != "paired":
            logger.info(f"BLE key for {vin} accepted")
            self._setBleStatus(vin, "paired")

    def _notePairingResult(self, vin, ok, reason):
        now = time.time()
        self._pairingAttempts[vin.upper()] = {
            "ok": bool(ok),
            "at": now,
            "message": (
                (
                    "Pairing request sent; within 30 seconds, tap your key card "
                    "on the card reader in the car (the car shows nothing until "
                    "you do), then accept on the screen"
                )
                if ok
                else reason
            ),
        }
        paired = self._storedStatus(vin)["status"] == "paired"
        if ok:
            # A paired car stays paired; the window still opens, so a
            # refusal before the owner taps the card is not a refusal.
            self._setBleStatus(vin, "paired" if paired else "pairing", now)
        elif not paired:
            # Only a key refusal changes a paired car's status.
            self._setBleStatus(vin, "pairing_failed")

    def _inPairingWindow(self, vin):
        vin = self._settingsKey(vin)
        with self.master.settingsLock:
            rec = (self.master.settings.get("Vehicles") or {}).get(vin)
            ble = rec.get("ble") if isinstance(rec, dict) else None
            sent = ble.get("pairingSent") if isinstance(ble, dict) else None
        return (
            isinstance(sent, (int, float)) and time.time() - sent < self.PAIRING_WINDOW
        )

    def _noteBleRefusal(self, vin, output):
        if not self._isKeyRefusal(output):
            return False
        if self._inPairingWindow(vin):
            # The owner has not tapped the key card yet.
            logger.debug(f"BLE key for {vin} not yet accepted; pairing in progress")
            return True
        # Retries see the same refusal: record it once.
        if self._storedStatus(vin)["status"] != "refused":
            logger.info(f"BLE key for {vin} refused; re-pair from the vehicle page")
            self._setBleStatus(vin, "refused")
        return True

    def _claimKeyedVehicles(self):
        # The one place settings["Vehicles"] feeds the registry: it is the BLE
        # key store. Releases before 1.4.0 never recorded pairing, and
        # scanForVehicles makes a key for every known VIN, so a key is the
        # only evidence there is. On the upgrade boot (no saved registry yet)
        # every keyed VIN is seeded with an unproven claim, which keeps BLE
        # being tried without making the car managed; proof moves a claim to
        # paired, a refusal drops it. Later boots claim only cars the
        # registry still holds, plus paired ones, so an expired or forgotten
        # car is not brought back on every restart.
        with self.master.settingsLock:
            blob = self.master.settings.get("vehicleRegistry")
            upgradeBoot = not (
                isinstance(blob, dict) and isinstance(blob.get("vehicles"), dict)
            )
            entries = list((self.master.settings.get("Vehicles") or {}).items())
            seeds = []
            for vin, rec in entries:
                if not isinstance(rec, dict) or "privKey" not in rec:
                    continue
                if not isinstance(vin, str) or not isWellFormedVIN(vin):
                    continue
                ble = rec.get("ble")
                status = ble.get("status") if isinstance(ble, dict) else None
                seeds.append((vin, status))
        for vin, status in seeds:
            try:
                if status == "paired":
                    self.registry.getOrCreate(vin, "TeslaBLE").claim(
                        "TeslaBLE", True, "paired"
                    )
                    continue
                if upgradeBoot:
                    v = self.registry.getOrCreate(vin, "TeslaBLE")
                else:
                    v = self.registry.get(vin)
            except ValueError:
                continue
            # A refused key is not claimed; the upgrade boot still lists the car.
            if v is not None and status != "refused":
                self._claimUnproven(v)

    def __del__(self):
        self._stop_dbus_session()

    def isDocker(self):
        if self.isDockerCached is not None:
            return self.isDockerCached
        else:
            cgroup = Path("/proc/self/cgroup")
            self.isDockerCached = Path("/.dockerenv").is_file() or (
                cgroup.is_file() and "docker" in cgroup.read_text()
            )
            return self.isDockerCached
