"""Spoelbeurt starten via de UC100 (pass-through) met de duty flush van de Rada zelf.

Werking (volgens de Rada Modbus-gids, nog niet op locatie getest):
1. HA controleert de box (bereikbaar, geen storing, niet al bezig, laatste spoelbeurt > 24 uur)
   en de veiligheidssensoren (slot dicht, geen beweging).
2. HA zet de Rada-klok gelijk (reg 288-289) en schrijft het spoelprogramma (reg 280-285):
   STANDARD, wachttijd 1 dag, duur, setpoint, starttijd = nu + aanlooptijd, opwarmtijd.
3. De Rada spoelt zelf op de starttijd. Gaat LoRa weg, dan maakt de Rada de spoelbeurt gewoon af.
4. Na starttijd + opwarmtijd + duur + marge zet HA het programma weer UIT (type 0), zodat
   de Rada niet de volgende dag uit zichzelf opnieuw spoelt.
5. Resultaat: nieuwe datum "laatste spoelbeurt" (reg 290-291) + spoelresultaat per tappunt.
Wordt een veiligheidssensor onveilig, dan stopt HA de mengkraan (reg 4 = 0) en zet het programma uit.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_time, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FLUSH_MINUTES,
    CONF_LEAD_MINUTES,
    CONF_SAFETY,
    CONF_SETPOINT,
    DEFAULT_FLUSH_MINUTES,
    DEFAULT_LEAD_MINUTES,
    DEFAULT_SETPOINT,
)
from .hub import TTNHub
from .rada import (
    FLUSH_OFF,
    FLUSH_STANDARD,
    PASSTHROUGH_PORT,
    REG_CLOCK,
    REG_FLUSH_BLOCK,
    REG_VALVE_STATUS,
    FlushSettings,
    flush_block,
    parse_response,
    set_clock,
    stop_valve,
)

_LOGGER = logging.getLogger(__name__)

# veilige toestanden van veiligheidsentiteiten (lock: locked, binary_sensor deur/beweging: off)
SAFE_STATES = {"locked", "off", "closed"}
# mengkraan-status waarin niet gestart mag worden: spoelen, commissioning, desinfectie, storing
BLOCKED_VALVE = {4, 5, 6, 7}

SCHEDULED, CONFIRMED, RUNNING, FINISHING, DONE, FAILED, STOPPED = (
    "gepland", "gepland (bevestigd)", "bezig", "wacht op resultaat", "klaar", "mislukt", "gestopt",
)
ACTIVE = {SCHEDULED, CONFIRMED, RUNNING, FINISHING}

MARGIN = timedelta(minutes=3)          # na het geplande einde het programma uitzetten
RESULT_TIMEOUT = timedelta(minutes=45)  # langer dan het rapportage-interval van 30 min
MIN_INTERVAL = timedelta(hours=24)      # wachttijd 1 dag: eerder slaat de Rada de spoelbeurt over


class FlushManager:
    """Spoelbeurten per box (key = HA-subdevice-id, bijv. 'rada-modbus_box03')."""

    def __init__(self, hass: HomeAssistant, hub: TTNHub, entry: ConfigEntry) -> None:
        self.hass = hass
        self.hub = hub
        opts = entry.options
        self.settings = FlushSettings(
            duration_s=int(opts.get(CONF_FLUSH_MINUTES, DEFAULT_FLUSH_MINUTES)) * 60,
            setpoint_c=float(opts.get(CONF_SETPOINT, DEFAULT_SETPOINT)),
        )
        self.lead = timedelta(minutes=int(opts.get(CONF_LEAD_MINUTES, DEFAULT_LEAD_MINUTES)))
        self.options = opts
        self.jobs: dict[str, dict[str, Any]] = dict(hub.stored_flush)
        self._unsubs: dict[str, list] = {}

    # ---------- lifecycle ----------
    @callback
    def async_setup(self) -> None:
        """Na een herstart: lopende spoelbeurten weer opvolgen."""
        for dev_id, job in self.jobs.items():
            if job["state"] in ACTIVE:
                self._arm(dev_id)

    @callback
    def async_unload(self) -> None:
        for dev_id in list(self._unsubs):
            self._disarm(dev_id)

    def safety_entities(self, box: int) -> list[str]:
        return list(self.options.get(CONF_SAFETY.format(box)) or [])

    # ---------- start / stop ----------
    async def async_start(self, dev_id: str) -> None:
        dev = self.hub.devices.get(dev_id)
        info = (dev or {}).get("info", {})
        box, parent = info.get("box"), info.get("parent")
        if not dev or not box or not parent:
            raise HomeAssistantError("Onbekende Rada-box")
        job = self.jobs.get(dev_id)
        if job and job["state"] in ACTIVE:
            raise HomeAssistantError(f"Box {box}: er loopt al een spoelbeurt ({job['state']})")

        fields = dev.get("fields", {})
        if not self.hub.is_fresh(dev_id) or fields.get("modbus_ok") is False:
            raise HomeAssistantError(f"Box {box}: geen recente gegevens, box niet bereikbaar")
        if fields.get("valve_status_code") in BLOCKED_VALVE:
            raise HomeAssistantError(f"Box {box}: mengkraan staat op '{fields.get('valve_status')}'")
        if fields.get("duty_flush_fault"):
            raise HomeAssistantError(f"Box {box}: de vorige spoelbeurt gaf een storing, eerst controleren")

        now = dt_util.now()
        start = now.replace(second=0, microsecond=0) + self.lead + timedelta(minutes=1)
        last = _local(fields.get("duty_flush_last"))
        if last and start - last < MIN_INTERVAL:
            raise HomeAssistantError(
                f"Box {box}: laatste spoelbeurt was {last:%d-%m %H:%M}; binnen 24 uur slaat de Rada hem over"
            )
        problem = self._unsafe(box)
        if problem:
            raise HomeAssistantError(f"Box {box}: niet veilig: {problem}")

        start_minutes = start.hour * 60 + start.minute
        try:
            await self.hub.async_send_downlink(parent, PASSTHROUGH_PORT, set_clock(box, now))
            await self.hub.async_send_downlink(
                parent, PASSTHROUGH_PORT, flush_block(box, FLUSH_STANDARD, start_minutes, self.settings)
            )
        except ConnectionError as err:
            raise HomeAssistantError(f"Box {box}: downlink niet verstuurd: {err}") from err

        end = start + timedelta(seconds=self.settings.warmup_s + self.settings.duration_s)
        self.jobs[dev_id] = {
            "box": box,
            "parent": parent,
            "state": SCHEDULED,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "start_minutes": start_minutes,
            "disabled": False,
            "info": f"start {start:%H:%M}, {self.settings.duration_s // 60} min",
        }
        _LOGGER.info("Box %s: spoelbeurt gepland om %s", box, f"{start:%H:%M}")
        self._arm(dev_id)
        self._publish(dev_id)

    async def async_stop(self, dev_id: str, reason: str = "handmatig gestopt") -> None:
        job = self.jobs.get(dev_id)
        dev = self.hub.devices.get(dev_id, {})
        info = dev.get("info", {})
        box, parent = info.get("box"), info.get("parent")
        if not box or not parent:
            raise HomeAssistantError("Onbekende Rada-box")
        start_minutes = job["start_minutes"] if job else 0
        try:
            await self.hub.async_send_downlink(parent, PASSTHROUGH_PORT, stop_valve(box))
            await self.hub.async_send_downlink(
                parent, PASSTHROUGH_PORT, flush_block(box, FLUSH_OFF, start_minutes, self.settings)
            )
        except ConnectionError as err:
            raise HomeAssistantError(f"Box {box}: stoppen niet verstuurd: {err}") from err
        if job:
            job.update(state=STOPPED, disabled=True, info=reason)
        else:
            self.jobs[dev_id] = {"box": box, "parent": parent, "state": STOPPED, "disabled": True,
                                 "start": None, "end": None, "start_minutes": 0, "info": reason}
        _LOGGER.warning("Box %s: spoelbeurt gestopt (%s)", box, reason)
        self._disarm(dev_id)
        self._publish(dev_id)

    async def _async_disable(self, dev_id: str) -> None:
        """Programma uitzetten na het geplande einde (voorkomt een spoelbeurt morgen)."""
        job = self.jobs.get(dev_id)
        if not job or job["disabled"]:
            return
        try:
            await self.hub.async_send_downlink(
                job["parent"], PASSTHROUGH_PORT,
                flush_block(job["box"], FLUSH_OFF, job["start_minutes"], self.settings),
            )
        except ConnectionError as err:
            _LOGGER.error("Box %s: programma uitzetten mislukt (%s), opnieuw over 5 min", job["box"], err)
            self._later(dev_id, dt_util.utcnow() + timedelta(minutes=5), self._async_disable)
            return
        job["disabled"] = True
        if job["state"] in ACTIVE:
            job["state"] = FINISHING
        self._publish(dev_id)

    # ---------- terugmelding ----------
    @callback
    def handle_response(self, parent: str, payload: bytes) -> None:
        """Antwoord van een Rada via pass-through (fPort 10)."""
        resp = parse_response(payload)
        if resp is None:
            _LOGGER.warning("Ongeldig pass-through-antwoord van %s: %s", parent, payload.hex())
            return
        dev_id, job = next(
            ((d, j) for d, j in self.jobs.items() if j["parent"] == parent and j["box"] == resp.slave),
            (None, None),
        )
        if job is None:
            return
        if resp.exception is not None:
            what = {REG_CLOCK: "klok", REG_FLUSH_BLOCK: "spoelprogramma", REG_VALVE_STATUS: "stop"}
            job["info"] = f"Rada weigerde opdracht (Modbus-fout {resp.exception})"
            if job["state"] in ACTIVE and not job["disabled"]:
                job["state"] = FAILED
                self._disarm(dev_id)
                # programma voor de zekerheid uitzetten
                self.hass.async_create_task(self._async_disable(dev_id))
            _LOGGER.error("Box %s: %s (%s)", job["box"], job["info"], what)
        elif resp.address == REG_FLUSH_BLOCK and job["state"] == SCHEDULED and not job["disabled"]:
            job["state"] = CONFIRMED
        self._publish(dev_id)

    @callback
    def handle_box_update(self, parent: str, boxes: list[int]) -> None:
        """Nieuwe meetwaarden: bezig / klaar bepalen."""
        for dev_id, job in self.jobs.items():
            if job["parent"] != parent or job["box"] not in boxes or job["state"] not in ACTIVE:
                continue
            fields = self.hub.devices.get(dev_id, {}).get("fields", {})
            start = dt_util.parse_datetime(job["start"])
            last = _local(fields.get("duty_flush_last"))
            if start and last and last >= start - timedelta(minutes=1):
                result = fields.get("outlet_1_duty_flush") or "?"
                job["result"] = result
                if job["disabled"]:
                    job["state"] = DONE if result == "OK" else FAILED
                    job["info"] = f"resultaat tappunt 1: {result}"
                    self._disarm(dev_id)
                else:
                    job["info"] = f"gespoeld ({result}), programma wordt nog uitgezet"
            elif fields.get("valve_status_code") == 4:
                job["state"] = RUNNING
            self._publish(dev_id)

    # ---------- timers en veiligheid ----------
    @callback
    def _arm(self, dev_id: str) -> None:
        self._disarm(dev_id)
        job = self.jobs[dev_id]
        end = dt_util.parse_datetime(job["end"])
        now = dt_util.utcnow()
        if not job["disabled"]:
            self._later(dev_id, max(end + MARGIN, now + timedelta(seconds=5)), self._async_disable)
        self._later(dev_id, max(end + RESULT_TIMEOUT, now + timedelta(seconds=10)), self._async_timeout)
        entities = self.safety_entities(job["box"])
        if entities:

            @callback
            def _changed(event: Event[EventStateChangedData]) -> None:
                state = event.data["new_state"]
                if (state is None or state.state not in SAFE_STATES) and self.jobs[dev_id]["state"] in ACTIVE:
                    name = event.data["entity_id"]
                    self.hass.async_create_task(self.async_stop(dev_id, f"veiligheid: {name}"))

            self._unsubs[dev_id].append(async_track_state_change_event(self.hass, entities, _changed))

    @callback
    def _later(self, dev_id: str, when: datetime, job) -> None:
        async def _run(_now) -> None:
            await job(dev_id)

        self._unsubs.setdefault(dev_id, []).append(async_track_point_in_time(self.hass, _run, when))

    @callback
    def _disarm(self, dev_id: str) -> None:
        for unsub in self._unsubs.pop(dev_id, []):
            unsub()
        self._unsubs[dev_id] = []

    async def _async_timeout(self, dev_id: str) -> None:
        job = self.jobs.get(dev_id)
        if job and job["state"] in ACTIVE:
            if not job["disabled"]:
                await self._async_disable(dev_id)
            job["state"] = FAILED
            job["info"] = "geen nieuwe spoeldatum ontvangen"
            self._disarm(dev_id)
            self._publish(dev_id)

    def _unsafe(self, box: int) -> str | None:
        entities = self.safety_entities(box)
        if not entities:
            return "geen veiligheidssensoren ingesteld (integratie → Configureren)"
        for entity_id in entities:
            state = self.hass.states.get(entity_id)
            if state is None or state.state not in SAFE_STATES:
                return f"{entity_id} = {state.state if state else 'onbekend'}"
        return None

    @callback
    def _publish(self, dev_id: str) -> None:
        job = self.jobs[dev_id]
        self.hub.set_fields(
            dev_id,
            {
                "flush_job": job["state"],
                "flush_job_start": job.get("start"),
                "flush_job_info": job.get("info"),
            },
        )
        self.hub.async_schedule_save()


def _local(value: Any) -> datetime | None:
    """Rada-tijd (lokale tijd zonder zone) naar datetime met HA-tijdzone."""
    if not value:
        return None
    parsed = dt_util.parse_datetime(str(value))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed
