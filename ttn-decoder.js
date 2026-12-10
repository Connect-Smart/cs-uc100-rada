/**
 * TTN v3 uplink payload formatter
 * Milesight UC100 (UC100-EA)  ->  meerdere Rada Outlook Sensor Boxen (Modbus RTU)
 *
 * Kanaalindeling (zie tools/uc100_downlinks.py), 2 kanalen per box, box N = Modbus-adres N:
 *   kanaal 2N-1 (uplink-index 2N-2): reg 290-293, Hold64 ABCDEFGH
 *       290-291 datum/tijd laatste spoelbeurt, 292 spoelresultaat tappunt 1, 293 tappunt 2
 *   kanaal 2N   (uplink-index 2N-1): reg 4-5, Hold32 ABCD
 *       4 mengkraan-status, 5 statusbits (tappunten, pomp, ventilator, PIR, sleutelschakelaar)
 *
 * Velden per box heten "box_<N>_<veld>"; de HA-integratie maakt daar per box een apparaat van.
 * fPort 10 = antwoord van een Rada op een schrijfopdracht (UC100 pass-through); dat verwerkt HA zelf.
 * Rada-registers volgens "Guide to Rada Outlook Modbus Networking" 1220450-W2-B.
 */

var PASSTHROUGH_PORT = 10;
var CHANNELS_PER_BOX = 2;
var OUTLETS = [1, 2];

var VALVE_STATUS = {
  0: "uit", 1: "aan", 2: "vol koud", 3: "pauze",
  4: "spoelen (duty flush)", 5: "commissioning", 6: "thermische desinfectie", 7: "storing"
};
var FLUSH_STATUS = {
  0: "OK", 1: "niet van toepassing", 2: "storing: geen warm water", 3: "storing: geen doorstroming"
};

// data length (bytes) per UC100 uplink data type code (bits 4-0)
function dataLength(code) {
  if (code === 0 || code === 1) return 1;                  // coil / discrete
  if (code === 2 || code === 3) return 2;                  // input16 / hold16
  if (code >= 8 && code <= 11) return 2;                   // int32 upper/lower 16 bits (aanname)
  if (code >= 4 && code <= 7) return 4;                    // 32 bit / float
  if (code >= 12 && code <= 15) return 8;                  // 64 bit / double
  return -1;
}

function decodeUplink(input) {
  var b = input.bytes;
  var d = {};
  var warnings = [];

  if (input.fPort === PASSTHROUGH_PORT) {
    return { data: { passthrough_response: hex(b) } };
  }

  var i = 0;
  var failedBoxes = {};  // box -> true als een kanaal mislukte (ff 15)
  var okBoxes = {};      // box -> true als een kanaal data gaf
  var periodic = false;  // gewoon rapport (geen los alarmpakket)

  while (i + 1 < b.length) {
    var ch = b[i], ty = b[i + 1];
    i += 2;

    if (ch === 0xff) {
      if (ty === 0x0b) { d.power_on = true; i += 1; }
      else if (ty === 0x01) { d.protocol_version = "v" + b[i]; i += 1; }
      else if (ty === 0x09) { d.hardware_version = "v" + b[i] + "." + (b[i + 1] >> 4); i += 2; }
      else if (ty === 0x0a) { d.firmware_version = "v" + b[i] + "." + b[i + 1]; i += 2; }
      else if (ty === 0x0f) { d.lorawan_class = ["A", "B", "C", "C->B"][b[i]]; i += 1; }
      else if (ty === 0x16) { d.serial_number = hex(b.slice(i, i + 8)); i += 8; }
      else if (ty === 0xff) { d.tsl_version = "v" + b[i] + "." + b[i + 1]; i += 2; }
      else if (ty === 0xfe) { d.reset_event = true; i += 1; }
      else if (ty === 0x15) { // Modbus-uitlezing mislukt
        failedBoxes[boxOf(b[i])] = true;
        periodic = true;
        i += 1;
      }
      else { warnings.push("onbekend ff-type 0x" + ty.toString(16)); break; }
    }
    else if (ch === 0xf9 && ty === 0x73) { // Modbus-kanaal (periodiek of alarm)
      var head = b[i], dt = b[i + 1];
      i += 2;
      var alarm = (head >> 6) & 0x03;          // 0 = periodiek, 3 = melding bij verandering
      var idx = head & 0x3f;
      var code = dt & 0x1f;
      var len = dataLength(code);
      if (len < 0 || i + len > b.length) { warnings.push("onbekend datatype " + code); break; }
      var lo = readLE(b.slice(i, i + Math.min(len, 4)));
      var hi = len === 8 ? readLE(b.slice(i + 4, i + 8)) : 0;
      i += len;
      if (((dt >> 5) & 0x03) === 1) continue;  // tweede waarde van een kanaal: niet gebruikt
      if (!alarm) periodic = true;
      var box = boxOf(idx);
      okBoxes[box] = true;
      var p = "box_" + box + "_";
      if (idx % CHANNELS_PER_BOX === 0) flushChannel(d, p, lo, hi);
      else statusChannel(d, p, lo);
      if (alarm === 3) d.last_change_box = box;
    }
    else if (ch === 0xf9 && ty === 0x74) { i += 9; }        // change-alarm delta, niet nodig
    else if (ch === 0x21 && ty === 0xce) { i += 23; }       // historische data: niet gebruikt
    else if (ch === 0x21 && ty === 0xcd) { break; }        // historische custom message
    else { warnings.push("onbekend kanaal 0x" + ch.toString(16) + " 0x" + ty.toString(16)); break; }
  }

  // bereikbaarheid per box (alleen bij een gewoon rapport, niet bij een los alarmpakket)
  var failed = [];
  for (var fb in failedBoxes) { d["box_" + fb + "_modbus_ok"] = false; failed.push("box " + fb); }
  for (var ob in okBoxes) { if (!failedBoxes[ob]) d["box_" + ob + "_modbus_ok"] = true; }
  if (periodic) {
    d.modbus_read_errors = failed.length;
    d.modbus_failed_fields = failed.length ? failed.join(", ") : "geen";
  }

  var out = { data: d };
  if (warnings.length) out.warnings = warnings;
  return out;
}

/* ---------- kanalen ---------- */
function boxOf(idx) { return Math.floor(idx / CHANNELS_PER_BOX) + 1; }

// Hold64 ABCDEFGH: waarde = r290<<48 | r291<<32 | r292<<16 | r293, little endian verstuurd
function flushChannel(d, p, lo, hi) {
  radaDate(d, p + "duty_flush_last", hi);
  var res = [lo >>> 16, lo & 0xffff];   // tappunt 1 (reg 292), tappunt 2 (reg 293)
  var fault = false;
  OUTLETS.forEach(function (n, k) {
    var key = p + "outlet_" + n + "_duty_flush";
    enumOf(FLUSH_STATUS)(d, key, res[k]);
    if (res[k] === 2 || res[k] === 3) fault = true;
  });
  d[p + "duty_flush_fault"] = fault;
}

// Hold32 ABCD: waarde = r4<<16 | r5
function statusChannel(d, p, v) {
  var status = v >>> 16, bits = v & 0xffff;
  enumOf(VALVE_STATUS)(d, p + "valve_status", status);
  d[p + "outlook_status"] = bits;
  OUTLETS.forEach(function (n) { d[p + "outlet_" + n + "_active"] = ((bits >> (n - 1)) & 1) === 1; });
  d[p + "pump_active"] = ((bits >> 8) & 1) === 1;
  d[p + "fan_active"] = ((bits >> 9) & 1) === 1;
  d[p + "disinfection_pir_active"] = ((bits >> 10) & 1) === 1;
  d[p + "key_switch_active"] = ((bits >> 11) & 1) === 1;
}

/* ---------- veldconversies ---------- */
function enumOf(map) {
  return function (d, k, v) { d[k] = map[v] !== undefined ? map[v] : "onbekend (" + v + ")"; d[k + "_code"] = v; };
}
// Rada "Generic date and time": bits 31-24 jaar na 2000, 23-16 dag, 15-12 maand, 11-0 minuten na middernacht
function radaDate(d, k, v) {
  var mon = (v >>> 12) & 0x0f, day = (v >>> 16) & 0xff, mins = v & 0x0fff;
  if (!v || mon < 1 || mon > 12 || day < 1 || day > 31 || mins >= 1440) { d[k] = null; return; }
  var y = 2000 + ((v >>> 24) & 0xff);
  d[k] = y + "-" + pad(mon) + "-" + pad(day) + "T" + pad(Math.floor(mins / 60)) + ":" + pad(mins % 60) + ":00";
}

/* ---------- helpers ---------- */
function pad(n) { return (n < 10 ? "0" : "") + n; }
function hex(a) { var s = ""; for (var j = 0; j < a.length; j++) s += ("0" + a[j].toString(16)).slice(-2); return s; }
function readLE(a) {
  var v = 0;
  for (var j = a.length - 1; j >= 0; j--) v = v * 256 + a[j];
  return v;
}

if (typeof module !== "undefined") module.exports = { decodeUplink: decodeUplink };
