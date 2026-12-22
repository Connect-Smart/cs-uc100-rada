# CS UC100 Rada: Rada Outlook → Milesight UC100-EA → TTN → Home Assistant

Meerdere Rada Outlook Sensor Boxen (daisy-chain op één RS485-bus) uitlezen met één UC100, via TTN naar Home Assistant.
Per box een eigen apparaat in HA, met knoppen **Desinfectie starten** en **Desinfectie afbreken** (thermische desinfectie van de Rada zelf).

Inhoud:
- `ttn-decoder.js`: payload formatter voor TTN (Uplink, type "Custom Javascript formatter")
- `*.py`, `manifest.json`, `translations/`: HA-integratie `cs_uc100_rada` (in de root, net als cs-ha-wt101)
- `rada.py`: Modbus-frames en registers van de Rada (ook bruikbaar zonder HA)
- `tests/`: tests (`pip install -r requirements_test.txt && pytest tests`)
- `tools/uc100_downlinks.py`: downlinks om de UC100 op afstand in te stellen (zie §2a)
- `tools/windows-usb-override.yml`: USB-doorgifte van de UC100 naar de Omarchy Windows-VM (voor de ToolBox)

## 1. Indeling

Box N heeft Modbus-adres N (dipswitch 1-5). 2 kanalen per box, dus maximaal 16 boxen:

| Kanaal | Registers | Type | Inhoud |
|---|---|---|---|
| 2N-1 | 290-293 | Hold64 ABCDEFGH | laatste spoelbeurt (datum/tijd), spoelresultaat tappunt 1 en 2 |
| 2N | 4-5 | Hold32 ABCD | mengkraan-status, statusbits (water loopt, pomp, ventilator, PIR, sleutelschakelaar) |

RS485: 9600 8N1, 50 ms / 500 ms / 3 retries. **Active pass-through aan, poort 10** (voor de desinfectieknoppen; de kanalen blijven werken).
Rapportage elke 1800 s. Per box een IF-THEN-regel: verandert het statuskanaal, dan direct een uplink (desinfectie gestart/klaar).
Watertemperatuur, storingscode en desinfectie zitten er niet in (te weinig kanalen).

## 2. Op locatie (collega)

1. **Sensor Boxen:** elke box een eigen adres met dipswitch 1-5 (1+2+4+8+16), oplopend 1..N.
   Alles DOWN = ongeldig adres. Aanpassen? Daarna de Sensor Box spanningsloos maken en weer aanzetten.
   Dipswitch 7-8 **niet** aanpassen (voeding). Staan ze UP (externe voeding), dan 5-12 V op +ve.
2. **Bedrading** NET-poort Sensor Box → UC100: RS485 DATA+, DATA−, **0V → GND (verplicht)**. Twisted pair (CAT5).
   Bij Reube (10-12-2026) werkte het pas met A en B **omgedraaid** ten opzichte van de labels: geen data? Wissel A en B.
   Controle: `--scan` (zie §2a) laat zien welke adressen antwoorden.
3. **Terminatie-schakelaar UC100:** op **∞ (uit)**. Alleen op 120 Ω zetten bij een lange kabel of veel leesfouten.
4. Adressering is getest: register 0 geeft het eigen adres terug (0-based adressen kloppen).
5. **Eenmalig per box (Rada Configuration Tool):** zet *Duty Flush Configuration* van het tappunt op **ENABLED**
   (reg 49 bit 0). HA schrijft dat register bewust niet, omdat in hetzelfde register de desinfectie-instelling staat.
6. Er mag maar één Modbus-master op de NET-poort. Voor de Rada Configuration Tool (laptop) moet de UC100 eraf.

## 2a. Op afstand instellen via downlinks (zonder laptop)

```bash
python3 tools/uc100_downlinks.py --scan                 # adresscan: kanaal N leest reg 0 van slave N (1-31)
python3 tools/uc100_downlinks.py --boxes 11 --full      # indeling voor 11 boxen + interval, RS485, pass-through, meldregels
```

Verstuur de hex-regels in volgorde via TTN: device → Messaging → Schedule downlink, FPort 85, Bytes, **Push to downlink queue**.
Max. 51 bytes per downlink; `--boxes 11 --full` geeft 16 downlinks (eenmalig, TTN fair use is ~10 per dag).
Getest op firmware 01.01: kanaalconfig, little-endian adres, 64-bit kanaal (reg 290-293) en adresscan met 11 boxen.
Meldregels (IF-THEN, f97d) werken op locatie: box 11 meldde op 22-12-2026 "aan", "pauze" en "spoelen" buiten het halfuurrapport om.

## 3. TTN

1. Maak een applicatie aan (bijv. `klant-legionella`) en voeg een end device toe: Milesight UC100, EU868, OTAA.
   Voer de keys van het label of uit de ToolBox in.
2. Payload formatters → Uplink → Custom Javascript → plak `ttn-decoder.js`.
3. API keys → key met rechten **Read application traffic** en **Write downlink application traffic** (nodig voor de desinfectieknoppen).
   Bewaar de key, want TTN toont hem maar één keer.

## 4. Home Assistant

1. Installeren:
   ```bash
   cd /config/custom_components
   git clone https://github.com/Connect-Smart/cs-uc100-rada.git   # bijwerken: git pull
   ```
   Herstart HA. Vanaf 0.4 verdwijnen de spoelknoppen van 0.3 vanzelf. **Overstap van versie 0.2 (`ttn_autosensors`):** verwijder eerst de oude integratie "TTN LoRaWAN auto-sensoren"
   en voeg daarna **CS UC100 Rada** toe; het domein is veranderd.
2. Instellingen → Apparaten & diensten → Integratie toevoegen → **CS UC100 Rada**: cluster, Application ID, API key.
3. ⚙ Configureren:
   - **Devicefilter:** kies alleen de UC100 (bijv. `rada-modbus`); de boxen horen daar automatisch bij.

Op locatie al ingesteld (gelezen bij box 1 op 10-12-2026): eigen spoelprogramma van de Rada, STANDARD, elke 3 dagen om 13:00 Rada-tijd,
2 min op 32 °C. Dat blijft zo; HA schrijft niets in het spoelprogramma. Max. setpoint (reg 29) = 41 °C. Rada-klok loopt 1 uur voor.

Per box (apparaat "Rada box N" onder de UC100): mengkraan-status, water loopt, laatste spoelbeurt, spoelresultaat per tappunt,
spoelstoring, aanwezigheid (desinfectie-PIR), Modbus-verbinding, knoppen **Desinfectie starten/afbreken**,
status **Desinfectie (HA)** + info, **Laatste thermische desinfectie** en **Resultaat thermische desinfectie** (PASS/FAIL).

### Thermische desinfectie

**HA controleert niets vooraf** (slot, beweging, deur): dat regel je zelf met automatiseringen, bijvoorbeeld
de knop *Desinfectie afbreken* laten drukken als de deur opengaat of er beweging is. De Rada breekt zelf af bij
beweging op zijn eigen PIR, te lage temperatuur, een storing of stroomuitval.

Eenmalig door de installateur (Rada-tool): desinfectie aan (hoofdschakelaar reg 28 bit 1), type en waarden (reg 93, 95-99),
PIR per Sensor Box aangesloten. Volgens de gids moet de mengkraan UIT staan en zijn de tappunten 15 min niet gebruikt.

0. **Aanzetten (sinds 0.4.3, gebeurt vanzelf bij elke start):** HA leest reg 49-56 en schrijft ze terug met bit 1 (desinfectie
   toegestaan) aan in reg 49 en 56, voor tappunt 1 en 2. De rest blijft gelijk. Lukt dit niet, dan volgt er geen Arm.
   Blijvend aanzetten werkt via Modbus niet: de Rada bevestigt het, maar zet het zelf weer uit (gezien op box 1-4, 10 en 11).
1. **Starten:** eerst Arm (reg 306 = 0x6172), wachten op de bevestiging, dan pas Trigger (reg 307 = 0x5452). De Rada eist
   max. 10 s ertussen: komt de bevestiging van Arm later dan 7 s, dan wordt Trigger niet verstuurd en geeft de knop een fout.
   Status *geaccepteerd* betekent alleen dat de Rada de opdracht aannam; pas *bezig* betekent dat de desinfectie loopt.
   (Tot 0.4.1 gingen Arm en Trigger in één FC16-opdracht: box 11 bevestigde die op 22-12-2026, maar er startte niets.)
2. **Bezig:** mengkraan-status 6 (via de melding-bij-verandering). Na 5 min nog geen status 6: HA leest reg 4 zelf uit.
3. **Klaar:** status niet meer 6 → na 1 min leest HA reg 156-159 (datum + PASS/FAIL). Na 90 min in elk geval.
4. **Afbreken:** reg 308 (altijd mogelijk, ook als de desinfectie niet vanuit HA gestart is).
   **Daarna kan er heet water in de leidingen staan.**

Downlinks per desinfectie: 5-6 (lezen, aanzetten, Arm, Trigger, resultaat, soms status). TTN fair use ~10 per dag per device (alle 11 boxen samen).

## 5. Risico's en open punten

- **Desinfectie vanuit HA is één keer op locatie gelukt:** box 11, 22-12-2026, 14:03-14:22, resultaat PASS (0.4.2, losse Arm en Trigger).
- **Nog niet opgelost:** box 10 weigerde Arm die dag twee keer met Modbus-fout 3 (ongeldige waarde). Box 11 weigerde de eerste keer ook,
  maar accepteerde een minuut later wel. Oorzaak onbekend: desinfectie die uit stond, of de sleutelschakelaar die de PIR overbrugt.
- Het aanzetten vlak voor de start (0.4.3) is nog niet op locatie getest. Reg 308 (afbreken) ook niet; de gids noemt geen waarde, HA stuurt 1.
- Desinfectie na "pauze" of watergebruik is volgens de gids 15 min geblokkeerd.
- Pass-through-antwoord op poort 10 is getest (lezen van box 1, ~3 s heen en terug).
- **Airtime:** rapport van 11 boxen is ~220 bytes (~0,4 s bij SF7). Interval niet korter dan 30 min (TTN fair use 30 s/dag).
- Thermische desinfectie levert vol heet water op alle tappunten. Veiligheid (kamer leeg en op slot) zit niet in de integratie
  maar in HA-automatiseringen; de Rada-PIR is de beveiliging die ook werkt als LoRa of HA wegvalt.
- *Laatste spoelbeurt* en *Laatste thermische desinfectie* tonen Rada-tijd; de Rada-klok loopt nu 1 uur voor.
