/**
 * TTN v3 uplink payload formatter
 * Milesight UC100 (firmware v2 / UC100-EA)  ->  Rada Outlook (Modbus RTU)
 *
 * Kanaalindeling MOET gelijk zijn aan de tabel in README.md (ToolBox-kanaal 1 = index 0).
 * Rada-registers volgens "Guide to Rada Outlook Modbus Networking" 1220450-W2-B.
 */

var OUTLETS = [1, 2, 3, 4, 5, 6];

var VALVE_STATUS = {
  0: "uit", 1: "aan", 2: "vol koud", 3: "pauze",
  4: "spoelen (duty flush)", 5: "commissioning", 6: "thermische desinfectie", 7: "storing"
};
var VALVE_ERROR = {
  0: "geen", 1: "overtemperatuur", 2: "motor vast", 3: "motorkalibratie",
  4: "klepstoring", 5: "temperatuursensor defect", 6: "niet geconfigureerd"
};
var FLUSH_STATUS = {
  0: "OK", 1: "niet van toepassing", 2: "storing: geen warm water", 3: "storing: geen doorstroming"
};
var FLUSH_TYPE = { 0: "uit", 1: "standaard", 2: "smart" };

// index = UC100 uplink channel id (0-based) = ToolBox-kanaal - 1
var CHANNELS = [
  { key: "valve_status", fn: enumOf(VALVE_STATUS) },        // ch1  reg 4
  { key: "outlook_status", fn: outlookStatus },             // ch2  reg 5
  { key: "valve_temperature", fn: tempTenth },              // ch3  reg 6
  { key: "valve_error", fn: enumOf(VALVE_ERROR) },          // ch4  reg 8
  { key: "valve_hours_unused", fn: raw },                   // ch5  reg 128
  { key: "duty_flush_last", fn: radaDate },                 // ch6  reg 290-291
  { key: "outlet_1_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch7  reg 292
  { key: "outlet_2_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch8  reg 293
  { key: "outlet_3_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch9  reg 294
  { key: "outlet_4_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch10 reg 295
  { key: "outlet_5_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch11 reg 296
  { key: "outlet_6_duty_flush", fn: enumOf(FLUSH_STATUS) }, // ch12 reg 297
  { key: "duty_flush_type", fn: enumOf(FLUSH_TYPE) },       // ch13 reg 280
  { key: "hours_since_disinfection", fn: raw },             // ch14 reg 155
  { key: "disinfection_last", fn: radaDate },               // ch15 reg 156-157
  { key: "disinfection_result", fn: enumOf({ 0: "FAIL", 1: "PASS" }) }, // ch16 reg 159
  { key: "outlet_1_hours_since_used", fn: raw },            // ch17 reg 133
  { key: "outlet_2_hours_since_used", fn: raw },            // ch18 reg 134
  { key: "outlet_3_hours_since_used", fn: raw },            // ch19 reg 135
  { key: "outlet_4_hours_since_used", fn: raw },            // ch20 reg 136
  { key: "outlet_5_hours_since_used", fn: raw },            // ch21 reg 137
  { key: "outlet_6_hours_since_used", fn: raw }             // ch22 reg 138
];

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
  var i = 0;
  var failed = [];     // velden waarvan de Modbus-uitlezing mislukte (ff 15)
  var modbus = false;  // bevat dit bericht Modbus-data?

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
      else if (ty === 0x19) { // oud UC100-formaat (v1): kanaal, lengte, type, data
        var oi = b[i], ot = b[i + 2];
        i += 3;
        modbus = true;
        var olen = (ot <= 1) ? 1 : (ot <= 3) ? 2 : 4;
        var ov = readLE(b.slice(i, i + olen), false);
        i += olen;
        var odef = CHANNELS[oi];
        if (odef) odef.fn(d, odef.key, ov); else d["chn" + (oi + 1)] = ov;
      }
      else if (ty === 0x15) { // Modbus-uitlezing mislukt
        var idx = b[i]; i += 1;
        failed.push(nameOf(idx));
        modbus = true;
      }
      else { warnings.push("onbekend ff-type 0x" + ty.toString(16)); break; }
    }
    else if (ch === 0xf9 && ty === 0x73) { // Modbus-kanaal (periodiek of alarm)
      var head = b[i], dt = b[i + 1];
      i += 2;
      modbus = true;
      var alarm = (head >> 6) & 0x03;          // bij periodieke rapportage 0
      var idx2 = head & 0x3f;
      var signed = (dt & 0x80) !== 0;
      var second = ((dt >> 5) & 0x03) === 1;
      var code = dt & 0x1f;
      var len = dataLength(code);
      if (len < 0 || i + len > b.length) { warnings.push("onbekend datatype " + code); break; }
      var v = readLE(b.slice(i, i + len), signed);
      i += len;
      var def = CHANNELS[idx2];
      var key = def ? def.key : "chn" + (idx2 + 1);
      if (second) key += "_reg2";
      if (def && !second) def.fn(d, key, v); else d[key] = v;
      if (alarm) d[key + "_alarm"] = ["", "drempel", "drempel opgeheven", "wijziging"][alarm];
    }
    else if (ch === 0xf9 && ty === 0x74) { i += 9; }        // change-alarm delta, niet nodig
    else if (ch === 0x21 && ty === 0xce) {                  // historische data (retransmissie)
      var ts = readLE(b.slice(i, i + 4), false);
      var idx3 = b[i + 4];
      var ctrl = b[i + 5] | (b[i + 6] << 8);
      var ok = (ctrl >> 8) & 1;
      var val = readLE(b.slice(i + 7, i + 11), (ctrl >> 15) & 1);
      i += 23;
      d.history = d.history || [];
      var h = { time: new Date(ts * 1000).toISOString(), field: nameOf(idx3) };
      if (ok) { var tmp = {}; CHANNELS[idx3] ? CHANNELS[idx3].fn(tmp, "v", val) : (tmp.v = val); h.value = tmp.v; }
      else h.read_error = true;
      d.history.push(h);
    }
    else if (ch === 0x21 && ty === 0xcd) { break; }        // historische custom message
    else { warnings.push("onbekend kanaal 0x" + ch.toString(16) + " 0x" + ty.toString(16)); break; }
  }

  // altijd meesturen bij Modbus-data, zodat een storing in HA ook weer "weg" kan gaan
  if (modbus) {
    d.modbus_read_errors = failed.length;
    d.modbus_failed_fields = failed.length ? failed.join(", ") : "geen";
  }

  // samenvatting voor legionella-bewaking
  var flushKeys = OUTLETS.map(function (n) { return "outlet_" + n + "_duty_flush"; });
  var seen = flushKeys.filter(function (k) { return d[k] !== undefined; });
  if (seen.length) {
    d.duty_flush_fault = seen.some(function (k) { return d[k].indexOf("storing") === 0; });
  }

  var out = { data: d };
  if (warnings.length) out.warnings = warnings;
  return out;
}

/* ---------- veldconversies ---------- */
function raw(d, k, v) { d[k] = v; }
function enumOf(map) {
  return function (d, k, v) { d[k] = map[v] !== undefined ? map[v] : "onbekend (" + v + ")"; d[k + "_code"] = v; };
}
function tempTenth(d, k, v) {
  // Rada meet alleen tussen 25 en 65 °C; daarbuiten geen geldige waarde
  d[k] = v > 0 ? Math.round(v) / 10 : null;
}
function outlookStatus(d, k, v) {
  d[k] = v;
  OUTLETS.forEach(function (n) { d["outlet_" + n + "_active"] = ((v >> (n - 1)) & 1) === 1; });
  d.pump_active = ((v >> 8) & 1) === 1;
  d.fan_active = ((v >> 9) & 1) === 1;
  d.disinfection_pir_active = ((v >> 10) & 1) === 1;
  d.key_switch_active = ((v >> 11) & 1) === 1;
}
// Rada "Generic date and time": bits 31-24 jaar na 2000, 23-16 dag, 15-12 maand, 11-0 minuten na middernacht
function radaDate(d, k, v) {
  if (!v) { d[k] = null; return; }
  var y = 2000 + ((v >>> 24) & 0xff);
  var day = (v >>> 16) & 0xff;
  var mon = (v >>> 12) & 0x0f;
  var mins = v & 0x0fff;
  d[k] = y + "-" + pad(mon) + "-" + pad(day) + "T" + pad(Math.floor(mins / 60)) + ":" + pad(mins % 60) + ":00";
}

/* ---------- helpers ---------- */
function nameOf(idx) { return CHANNELS[idx] ? CHANNELS[idx].key : "chn" + (idx + 1); }
function pad(n) { return (n < 10 ? "0" : "") + n; }
function hex(a) { var s = ""; for (var j = 0; j < a.length; j++) s += ("0" + a[j].toString(16)).slice(-2); return s; }
function readLE(a, signed) {
  var v = 0;
  var n = Math.min(a.length, 4); // 64-bit types: lage 32 bits volstaan hier
  for (var j = n - 1; j >= 0; j--) v = v * 256 + a[j];
  if (signed) {
    var max = Math.pow(2, 8 * n);
    if (v >= max / 2) v -= max;
  }
  return v;
}

if (typeof module !== "undefined") module.exports = { decodeUplink: decodeUplink };
