# Rada Outlook → Milesight UC100-EA → TTN → Home Assistant

Inhoud:
- `ttn-decoder.js`: payload formatter voor TTN (Uplink, type "Custom Javascript formatter")
- `*.py`, `manifest.json`, `translations/`: HA-integratie `ttn_autosensors` (in de root, net als cs-ha-wt101) die zelf sensoren aanmaakt op basis van wat binnenkomt
- `tests/`: tests van de HA-integratie (`pip install -r requirements_test.txt && pytest tests`)
- `tools/uc100_downlinks.py`: downlinks om de UC100-kanalen op afstand in te stellen (zie §2a)
- `tools/windows-usb-override.yml`: USB-doorgifte van de UC100 naar de Omarchy Windows-VM (voor de ToolBox)
- dit bestand: UC100-instellingen, bedrading en checklist

## 1. UC100 instellen (ToolBox, via USB-C, wachtwoord standaard `123456`)

**LoRaWAN:** EU868, OTAA. Noteer DevEUI, AppEUI/JoinEUI en AppKey. Rapportage-interval: **1800 s (30 min)**.
Retransmissie (opnieuw versturen van data die niet aankwam): mag aan.

**RS485 (serieel):** 9600 baud, 8 databits, parity None, 1 stopbit.
Execution interval 50 ms, max. responstijd 500 ms, max. retries 3. Modbus RS485 bridge: **uit**.

**Modbus-kanalen.** Voor alle kanalen geldt: Slave ID = adres van de Rada Sensor Box (dipswitch 1-5, zie §2). Vul het adres in **zonder** 40001-offset. Sign uit.
De volgorde is vast: de decoder koppelt veldnamen aan het kanaalnummer.

| Kanaal | Naam | Adres | Aantal | Type | Byte order |
|---|---|---|---|---|---|
| 1 | valve_status | 4 | 1 | Holding register INT16 | AB |
| 2 | outlook_status | 5 | 1 | Holding INT16 | AB |
| 3 | valve_temp | 6 | 1 | Holding INT16 | AB |
| 4 | valve_error | 8 | 1 | Holding INT16 | AB |
| 5 | hours_unused | 128 | 1 | Holding INT16 | AB |
| 6 | flush_last | 290 | 2 | Holding INT32 | ABCD |
| 7 | flush_out1 | 292 | 1 | Holding INT16 | AB |
| 8 | flush_out2 | 293 | 1 | Holding INT16 | AB |
| 9 | flush_out3 | 294 | 1 | Holding INT16 | AB |
| 10 | flush_out4 | 295 | 1 | Holding INT16 | AB |
| 11 | flush_out5 | 296 | 1 | Holding INT16 | AB |
| 12 | flush_out6 | 297 | 1 | Holding INT16 | AB |
| 13 | flush_type | 280 | 1 | Holding INT16 | AB |
| 14 | hours_disinf | 155 | 1 | Holding INT16 | AB |
| 15 | disinf_last | 156 | 2 | Holding INT32 | ABCD |
| 16 | disinf_result | 159 | 1 | Holding INT16 | AB |
| 17 | unused_out1 | 133 | 1 | Holding INT16 | AB |
| 18 | unused_out2 | 134 | 1 | Holding INT16 | AB |
| 19 | unused_out3 | 135 | 1 | Holding INT16 | AB |
| 20 | unused_out4 | 136 | 1 | Holding INT16 | AB |
| 21 | unused_out5 | 137 | 1 | Holding INT16 | AB |
| 22 | unused_out6 | 138 | 1 | Holding INT16 | AB |

Kanalen 17-22 zijn optioneel. Laat ze weg als de airtime te hoog wordt (zie §5).

## 2. Op locatie (collega)

1. **Sensor Box van de Rada:** lees dipswitch 1-5 af = Modbus-adres. Zet dat als Slave ID in alle kanalen.
   Alles DOWN = ongeldig adres. Aanpassen? Daarna de Sensor Box spanningsloos maken en weer aanzetten.
   Dipswitch 7-8 **niet** aanpassen (voeding).
2. **Bedrading** NET-poort Sensor Box → UC100: RS485 DATA+ → A/485+, DATA− → B/485−, 0V → GND.
   Twisted pair (CAT5). Gebruik **niet** de +ve-draad.
   Geen data? Wissel A en B om.
3. **Terminatie-schakelaar UC100:** op **∞ (uit)**. Alleen op 120 Ω zetten bij een lange kabel of veel leesfouten.
4. **Test:** ToolBox → kanaal 1 → *Fetch*. Verwacht 0 (uit) of 3 (pauze).
   Controle van de adressering: een testkanaal op adres 0 hoort het slave-adres terug te geven, adres 110 hoort 20 te geven.
   Komt alles 1 register verschoven terug, zet dan alle adressen +1 en meld het.
5. **Rada-instellingen controleren:**
   - Spoelen (duty flush) staat **standaard UIT**. Het staat aan als `flush_type` (reg 280) 1 of 2 is en de tappunten per stuk zijn ingeschakeld.
   - Controleer ook of de klok van de Rada goed staat. De spoeltijd hangt ervan af en de klok verspringt niet mee met zomer/wintertijd.
6. Er mag maar één Modbus-master op de NET-poort. Voor de Rada Configuration Tool (laptop) moet de UC100 eraf.

## 2a. Op afstand instellen via downlinks (zonder laptop)

De UC100 kan via downlinks (fPort 85) worden ingesteld: interval, RS485, Modbus-timing en de kanalen.
Handig als de Rada een ander Modbus-adres heeft dan 1: geef het adres van de dipswitch door, dan zet je vanaf kantoor alle kanalen om.

```bash
python3 tools/uc100_downlinks.py --slave 5          # alleen de 22 kanalen, slave-adres 5
python3 tools/uc100_downlinks.py --slave 5 --full   # plus interval 1800 s, 9600 8N1, 50/500 ms, 3 retries, bridge uit
python3 tools/uc100_downlinks.py --slave 5 --full --names   # plus kanaalnamen (zichtbaar in ToolBox)
```

Verstuur de hex-regels in volgorde via TTN: device → Messaging → Schedule downlink, FPort 85, Bytes, **Push to downlink queue**.
Het laatste bericht vraagt direct een uplink op (`ff28ff`), zodat je in HA meteen ziet of het werkt.

Let op:
- Max. 51 bytes per downlink, daarom 5 berichten voor alle kanalen. Is het TTN-device Class A, dan gaat er maar één downlink mee na elke uplink.
- Getest op 9-12-2026 met UC100 firmware 01.01 (TTN-device staat als Class C, downlinks gaan direct): adres-bytevolgorde (little endian) klopt, alle 22 kanalen + namen + interval kwamen aan, daarna 22 leesfouten zonder Rada (zoals verwacht).
- Proefkanaal: `--test` (kanaal 32, adres 258), verwijderen met `--delete-test`.

## 3. TTN

1. Maak een applicatie aan (bijv. `klant-legionella`) en voeg een end device toe: Milesight UC100, EU868, OTAA.
   Voer de keys van het label of uit de ToolBox in.
2. Payload formatters → Uplink → Custom Javascript → plak `ttn-decoder.js`.
3. API keys → nieuwe key met recht **Read application traffic (uplink and downlink)**. Bewaar de key, want TTN toont hem maar één keer.

## 4. Home Assistant

1. Installeren, kies één van beide:
   - **Git (aanbevolen):**
     ```bash
     cd /config/custom_components
     git clone https://github.com/Connect-Smart/cs-uc100-rada.git
     ```
     Bijwerken: `cd /config/custom_components/cs-uc100-rada && git pull`, daarna HA herstarten.
   - **HACS:** HACS → ⋮ → Custom repositories → `https://github.com/Connect-Smart/cs-uc100-rada`, type *Integration*. Zoek daarna "TTN LoRaWAN auto-sensoren" en download.

   Herstart daarna HA.
2. Instellingen → Apparaten & diensten → Integratie toevoegen → **TTN LoRaWAN auto-sensoren**.
   Vul in: cluster `eu1.cloud.thethings.network`, Application ID, API key.
   **Devicefilter:** staan er meer devices in de TTN-applicatie (bijv. radiatorknoppen die al via een andere integratie lopen)?
   Integratie → ⚙ Configureren → kies alleen het Rada-device (bijv. `rada-modbus`). Andere devices worden dan uit deze integratie verwijderd.
3. Na het eerste bericht maakt HA per veld een entiteit aan, gegroepeerd per TTN-device.
   Nieuwe velden in de decoder worden vanzelf nieuwe entiteiten.
   Waarden blijven bewaard bij een herstart. Na 3 uur zonder bericht worden ze "niet beschikbaar".

De belangrijkste entiteiten voor legionella:
- `binary_sensor.<device>_spoelstoring`
- `sensor.<device>_tappunt_N_spoelresultaat`
- `sensor.<device>_laatste_spoelbeurt`
- `sensor.<device>_tappunt_N_uren_niet_gebruikt`
- `sensor.<device>_modbus_leesfouten`

## 5. Risico's en open punten

- **Airtime:** 22 kanalen zijn ongeveer 136 bytes per bericht. Bij SF7 is dat ok. Bij een slecht bereik (SF10-12) splitst de UC100 het bericht of loop je tegen de fair-use-limiet van TTN aan (30 s airtime per dag). Kijk na installatie naar `spreading_factor` in HA. Bij SF9 of hoger: haal kanalen 17-22 weg of verhoog het interval.
- Adressering (0- of 1-based) en byte order van de INT32-datums zijn **niet op een echt apparaat getest** (zie §2 stap 4).
- Dit systeem leest alleen uit; schrijven via LoRaWAN is bewust niet gebouwd. Thermische desinfectie geeft vol heet water op alle tappunten.
