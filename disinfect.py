"""Thermische desinfectie per Rada-box starten en afbreken via de UC100 (pass-through, fPort 10).

Bewust zonder veiligheidscontroles: die regelt de gebruiker zelf in HA-automatiseringen
(bijvoorbeeld de knop 'Desinfectie afbreken' laten drukken als de deur opengaat).
De Rada zelf breekt af bij beweging op zijn eigen PIR, te lage temperatuur of een storing.

Werking (Rada Modbus-gids 1220450-W2-B; op 22-12-2026 geslaagd op box 11 met alleen Arm en Trigger):
0. Aanzetten: reg 49-56 lezen en met bit 1 van reg 49 en 56 aan terugschrijven, vlak voor elke start.
   De Rada bevestigt die instelling wel, maar zet hem daarna zelf weer uit (gezien op box 1-4, 10 en 11).
1. Start: Arm (reg 306 = 0x6172), wachten op de bevestiging, dan pas Trigger (reg 307 = 0x5452).
   De Rada eist max. 10 s ertussen: komt de bevestiging te laat, dan wordt Trigger niet verstuurd.
   Niet samen in één FC16-opdracht: die bevestigde de Rada wel, maar er startte niets (box 11, 22-12-2026).
2. Bezig: mengkraan-status 6 (komt binnen via de melding-bij-verandering van de UC100).
   Na 5 min nog geen status 6: HA leest reg 4 zelf uit.
3. Klaar: status niet meer 6 -> HA leest reg 156-159 (datum en PASS/FAIL).
4. Afbreken: reg 308. Let op: daarna kan er heet water in de leidingen staan.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

from .hub import TTNHub
from .rada import (
    FC_READ_HOLDING,
    FC_WRITE_MULTIPLE,
    FC_WRITE_SINGLE,
    OUTLET_CONFIG_COUNT,
    PASSTHROUGH_PORT,
    REG_ABORT,
    REG_ARM,
    REG_OUTLET_CONFIG,
    REG_TRIGGER,
    VALVE_DISINFECTION,
    Response,
    abort,
    arm,
    decode_date,
    parse_responses,
    read_disinfection_log,
    read_outlet_config,
    read_valve_status,
    trigger,
    with_disinfection,
    write_outlet_config,
)

_LOGGER = logging.getLogger(__name__)

STARTING, STARTED, RUNNING, FINISHING, DONE, FAILED, ABORTED = (
    "starten", "geaccepteerd", "bezig", "afronden", "klaar", "mislukt", "afgebroken",
)
ACTIVE = {STARTING, STARTED, RUNNING, FINISHING}

REQUEST_TIMEOUT = 45                    # s, antwoord via LoRa kwam op locatie binnen ~3 s
ARM_WINDOW = 7                          # s, langer op Arm gewacht: Trigger haalt de 10 s van de Rada niet meer
CHECK_AFTER = timedelta(minutes=5)      # nog geen status 6: zelf reg 4 uitlezen
RESULT_DELAY = timedelta(minutes=1)     # na einde even wachten tot de Rada het logboek schrijft
MAX_DURATION = timedelta(minutes=90)    # daarna in elk geval het resultaat uitlezen
RETRY = timedelta(minutes=5)

MODBUS_ERRORS = {1: "ongeldige functie", 2: "ongeldig register", 3: "ongeldige waarde", 4: "storing in de box"}


class RadaError(HomeAssistantError):
    """Opdracht naar de Rada mislukt (geen antwoord, Modbus-fout of geen verbinding)."""


class RadaTimeout(RadaError):
    """Geen antwoord: onbekend of de Rada de opdracht heeft uitgevoerd."""


class DisinfectionManager:
    """Desinfecties per box (key = HA-subdevice-id, bijv. 'rada-modbus_box03')."""

    def __init__(self, hass: HomeAssistant, hub: TTNHub, entry: ConfigEntry) -> None:
        self.hass = hass
        self.hub = hub
        self.jobs: dict[str, dict[str, Any]] = dict(hub.stored_jobs)
        self._unsubs: dict[str, list] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # per UC100: verwachte antwoorden [(slave, functie, adres|None, future)]
        self._pending: dict[str, list[tuple[int, int, int | None, asyncio.Future]]] = {}

    # ---------- lifecycle ----------
    @callback
    def async_setup(self) -> None:
        """Na een herstart: lopende desinfecties weer opvolgen."""
        for dev_id, job in self.jobs.items():
            if job["state"] == STARTING:
                job.update(state=FAILED, info="onderbroken door herstart van HA (controleer de box)")
                self._publish(dev_id)
            elif job["state"] in ACTIVE:
                self._arm(dev_id)

    @callback
    def async_unload(self) -> None:
        for dev_id in list(self._unsubs):
            self._disarm(dev_id)
        for waiting in self._pending.values():
            for *_, fut in waiting:
                if not fut.done():
                    fut.cancel()

    # ---------- knoppen ----------
    async def async_start(self, dev_id: str) -> None:
        box, parent = self._box(dev_id)
        job = self.jobs.get(dev_id)
        if job and job["state"] in ACTIVE:
            raise HomeAssistantError(f"Box {box}: desinfectie loopt al ({job['state']})")

        self.jobs[dev_id] = job = {
            "box": box, "parent": parent, "state": STARTING,
            "start": dt_util.utcnow().isoformat(), "info": "opdracht verstuurd",
        }
        self._publish(dev_id)
        confirmed = True
        try:
            async with self._lock(parent):
                await self._enable(job)
                sent = self.hass.loop.time()
                await self._exchange(parent, [(arm(box), FC_WRITE_SINGLE, REG_ARM)])
                waited = self.hass.loop.time() - sent
                self._check_cancel(job)
                if waited > ARM_WINDOW:
                    raise RadaError(f"Arm pas na {waited:.0f} s bevestigd, Trigger daarom niet verstuurd")
                try:
                    await self._exchange(parent, [(trigger(box), FC_WRITE_SINGLE, REG_TRIGGER)])
                except RadaTimeout:
                    confirmed = False  # kan toch gestart zijn: blijven volgen
        except RadaError as err:
            if job["state"] != ABORTED:
                job.update(state=FAILED, info=f"start mislukt: {err}")
                self._publish(dev_id)
            raise HomeAssistantError(f"Box {box}: desinfectie niet gestart: {err}") from err

        if job["state"] == ABORTED:
            return
        info = "opdracht geaccepteerd, wacht op mengkraan-status desinfectie"
        if not confirmed:
            info = "Trigger niet bevestigd, kan toch gestart zijn; status wordt gecontroleerd"
        job.update(state=STARTED, info=info)
        _LOGGER.warning("Box %s: thermische desinfectie vanuit HA: %s", box, info)
        self._arm(dev_id)
        self._publish(dev_id)
        # status 6 kan al binnen zijn terwijl HA nog op de bevestiging wachtte
        if self.hub.devices[dev_id]["fields"].get("valve_status_code") == VALVE_DISINFECTION:
            self._status(dev_id, VALVE_DISINFECTION)

    @staticmethod
    def _check_cancel(job: dict[str, Any]) -> None:
        if job.get("cancel"):
            raise RadaError("afgebroken voordat Trigger verstuurd was")

    async def _enable(self, job: dict[str, Any]) -> None:
        """Desinfectie toestaan voor tappunt 1 en 2; de overige instellingen gaan ongewijzigd terug."""
        box, parent = job["box"], job["parent"]
        try:
            resp = (await self._exchange(parent, [(read_outlet_config(box), FC_READ_HOLDING, None)]))[0]
            self._check_cancel(job)
            if len(resp.values) != OUTLET_CONFIG_COUNT:
                raise RadaError(f"onverwacht antwoord op reg {REG_OUTLET_CONFIG}")
            config = with_disinfection(resp.values)
            if config == tuple(resp.values):
                return
            await self._exchange(parent, [(write_outlet_config(box, config), FC_WRITE_MULTIPLE, REG_OUTLET_CONFIG)])
        except RadaError as err:
            if job.get("cancel"):
                raise
            raise RadaError(f"desinfectie aanzetten mislukt: {err}") from err
        self._check_cancel(job)

    async def async_abort(self, dev_id: str, reason: str = "handmatig afgebroken") -> None:
        """Altijd toegestaan, ook als de desinfectie niet vanuit HA gestart is.

        Wacht niet op andere opdrachten, en houdt een lopende start tegen zolang Trigger nog niet weg is.
        """
        box, parent = self._box(dev_id)
        current = self.jobs.get(dev_id)
        if current and current["state"] == STARTING:
            current["cancel"] = True
        try:
            await self._exchange(parent, [(abort(box), FC_WRITE_SINGLE, REG_ABORT)])
        except RadaError as err:
            raise HomeAssistantError(f"Box {box}: afbreken mislukt: {err}") from err
        job = self.jobs.setdefault(dev_id, {"box": box, "parent": parent, "start": None})
        job.update(state=ABORTED, info=f"{reason}; let op: mogelijk heet water in de leidingen")
        _LOGGER.warning("Box %s: thermische desinfectie afgebroken (%s)", box, reason)
        self._disarm(dev_id)
        self._publish(dev_id)

    # ---------- pass-through ----------
    def _lock(self, parent: str) -> asyncio.Lock:
        return self._locks.setdefault(parent, asyncio.Lock())

    async def _request(self, parent: str, frames: list[tuple[bytes, int, int | None]]) -> list[Response]:
        """Eén reeks tegelijk per UC100."""
        async with self._lock(parent):
            return await self._exchange(parent, frames)

    async def _exchange(self, parent: str, frames: list[tuple[bytes, int, int | None]]) -> list[Response]:
        """Frames direct na elkaar versturen en op alle antwoorden wachten."""
        waiting = [(frame[0], fc, address, self.hass.loop.create_future()) for frame, fc, address in frames]
        pending = self._pending.setdefault(parent, [])
        pending.extend(waiting)
        try:
            for frame, *_ in frames:
                await self.hub.async_send_downlink(parent, PASSTHROUGH_PORT, frame)
            async with asyncio.timeout(REQUEST_TIMEOUT):
                responses = [await fut for *_, fut in waiting]
        except ConnectionError as err:
            raise RadaError(f"downlink niet verstuurd ({err})") from err
        except TimeoutError as err:
            raise RadaTimeout(f"geen antwoord binnen {REQUEST_TIMEOUT} s") from err
        finally:
            for item in waiting:
                pending.remove(item)
        for resp in responses:
            if resp.exception is not None:
                text = MODBUS_ERRORS.get(resp.exception, "onbekend")
                raise RadaError(f"Modbus-fout {resp.exception} ({text})")
        return responses

    @callback
    def handle_response(self, parent: str, payload: bytes) -> None:
        """Antwoord(en) van een Rada via pass-through (fPort 10)."""
        responses = parse_responses(payload)
        if not responses:
            _LOGGER.warning("Ongeldig pass-through-antwoord van %s: %s", parent, payload.hex())
            return
        for resp in responses:
            if not self._resolve(parent, resp):
                _LOGGER.debug("Onverwacht pass-through-antwoord van %s: %s in %s", parent, resp, payload.hex())

    @callback
    def _resolve(self, parent: str, resp: Response) -> bool:
        """Antwoord koppelen aan de eerste wachtende opdracht die erbij past."""
        for slave, fc, address, fut in self._pending.get(parent, []):
            if fut.done() or slave != resp.slave or fc != resp.function:
                continue
            if address is not None and resp.address is not None and address != resp.address:
                continue
            fut.set_result(resp)
            return True
        return False

    # ---------- terugmelding ----------
    @callback
    def handle_box_update(self, parent: str, boxes: list[int]) -> None:
        """Nieuwe mengkraan-status: bezig / afgelopen bepalen."""
        for dev_id, job in self.jobs.items():
            if job["parent"] != parent or job["box"] not in boxes:
                continue
            code = self.hub.devices.get(dev_id, {}).get("fields", {}).get("valve_status_code")
            self._status(dev_id, code)

    @callback
    def _status(self, dev_id: str, code: int | None) -> None:
        job = self.jobs[dev_id]
        if code == VALVE_DISINFECTION and job["state"] == STARTED:
            job.update(state=RUNNING, info="desinfectie bezig")
            self._publish(dev_id)
        elif code is not None and code != VALVE_DISINFECTION and job["state"] == RUNNING:
            job.update(state=FINISHING, info="afgelopen, resultaat wordt uitgelezen")
            self._later(dev_id, dt_util.utcnow() + RESULT_DELAY, self._async_result)
            self._publish(dev_id)

    async def _async_check_started(self, dev_id: str) -> None:
        job = self.jobs.get(dev_id)
        if not job or job["state"] != STARTED:
            return
        try:
            (resp,) = await self._request(job["parent"], [(read_valve_status(job["box"]), FC_READ_HOLDING, None)])
        except RadaError as err:
            job["info"] = f"status niet uitgelezen ({err}), nieuwe poging over 5 min"
            self._later(dev_id, dt_util.utcnow() + RETRY, self._async_check_started)
            self._publish(dev_id)
            return
        code = resp.values[0] if resp.values else None
        if code == VALVE_DISINFECTION:
            self._status(dev_id, code)
        else:
            # niet (meer) bezig: kort geleden afgebroken door de Rada, of nooit gestart -> logboek bekijkt het
            job.update(state=FINISHING, info=f"mengkraan-status {code}, resultaat wordt uitgelezen")
            self.hass.async_create_task(self._async_result(dev_id))
            self._publish(dev_id)

    async def _async_result(self, dev_id: str) -> None:
        job = self.jobs.get(dev_id)
        if not job or job["state"] not in ACTIVE:
            return
        try:
            (resp,) = await self._request(job["parent"], [(read_disinfection_log(job["box"]), FC_READ_HOLDING, None)])
        except RadaError as err:
            tries = job.get("tries", 0) + 1
            job["tries"] = tries
            if tries < 3:
                job["info"] = f"resultaat niet uitgelezen ({err}), nieuwe poging over 5 min"
                self._later(dev_id, dt_util.utcnow() + RETRY, self._async_result)
            else:
                job.update(state=FAILED, info=f"resultaat niet uitgelezen ({err})")
                self._disarm(dev_id)
            self._publish(dev_id)
            return
        hi, lo, _user, result = (list(resp.values) + [0, 0, 0, 0])[:4]
        when = decode_date((hi << 16) | lo)
        passed = result == 1
        started = dt_util.parse_datetime(job["start"]) if job.get("start") else None
        # Rada-klok kan afwijken (zomer-/wintertijd): ruime marge bij 'is dit de desinfectie van nu?'
        fresh = when is not None and (started is None or _local(when) >= started - timedelta(hours=3))
        job["result"] = "PASS" if passed else "FAIL"
        job["last"] = when.isoformat() if when else None
        if fresh:
            job.update(state=DONE if passed else FAILED, info=f"resultaat Rada: {job['result']}")
        else:
            job.update(state=FAILED, info="geen nieuwe desinfectie in het logboek van de Rada")
        self._disarm(dev_id)
        self._publish(dev_id)

    async def _async_timeout(self, dev_id: str) -> None:
        job = self.jobs.get(dev_id)
        if job and job["state"] in (STARTED, RUNNING):
            job.update(state=FINISHING, info="te lang geen einde gezien, resultaat wordt uitgelezen")
            self._publish(dev_id)
            await self._async_result(dev_id)

    # ---------- timers ----------
    @callback
    def _arm(self, dev_id: str) -> None:
        self._disarm(dev_id)
        job = self.jobs[dev_id]
        start = dt_util.parse_datetime(job["start"]) or dt_util.utcnow()
        now = dt_util.utcnow()
        soon = now + timedelta(seconds=5)
        if job["state"] == STARTED:
            self._later(dev_id, max(start + CHECK_AFTER, soon), self._async_check_started)
        if job["state"] == FINISHING:
            self._later(dev_id, soon, self._async_result)
        self._later(dev_id, max(start + MAX_DURATION, soon + timedelta(seconds=5)), self._async_timeout)

    @callback
    def _later(self, dev_id: str, when: datetime, job) -> None:
        async def _run(_now) -> None:
            await job(dev_id)

        self._unsubs.setdefault(dev_id, []).append(async_track_point_in_time(self.hass, _run, when))

    @callback
    def _disarm(self, dev_id: str) -> None:
        for unsub in self._unsubs.pop(dev_id, []):
            unsub()

    # ---------- helpers ----------
    def _box(self, dev_id: str) -> tuple[int, str]:
        info = self.hub.devices.get(dev_id, {}).get("info", {})
        box, parent = info.get("box"), info.get("parent")
        if not box or not parent:
            raise HomeAssistantError("Onbekende Rada-box")
        return box, parent

    @callback
    def _publish(self, dev_id: str) -> None:
        job = self.jobs[dev_id]
        fields: dict[str, Any] = {
            "disinfection_job": job["state"],
            "disinfection_job_start": job.get("start"),
            "disinfection_job_info": job.get("info"),
        }
        if "result" in job:
            fields["disinfection_result"] = job["result"]
            fields["disinfection_last"] = job.get("last")
        self.hub.set_fields(dev_id, fields)
        self.hub.async_schedule_save()


def _local(value: datetime) -> datetime:
    """Rada-tijd (zonder zone) als HA-lokale tijd."""
    return value.replace(tzinfo=dt_util.get_default_time_zone()) if value.tzinfo is None else value
