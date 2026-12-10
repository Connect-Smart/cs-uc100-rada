# CS UC100 Rada: Rada Outlook → Milesight UC100-EA → TTN → Home Assistant

Meerdere Rada Outlook Sensor Boxen (daisy-chain op één RS485-bus) uitlezen met één UC100, via TTN naar Home Assistant.
Per box een eigen apparaat in HA, met een knop **Spoelbeurt starten**.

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

RS485: 9600 8N1, 50 ms / 500 ms / 3 retries. **Active pass-through aan, poort 10** (voor de spoelknop; de kanalen blijven werken).
Rapportage elke 1800 s. Per box een IF-THEN-regel: verandert het statuskanaal, dan direct een uplink (spoelen gestart/klaar).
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
**Niet getest:** IF-THEN-meldregels (f97d) en pass-through.

## 3. TTN

1. Maak een applicatie aan (bijv. `klant-legionella`) en voeg een end device toe: Milesight UC100, EU868, OTAA.
   Voer de keys van het label of uit de ToolBox in.
2. Payload formatters → Uplink → Custom Javascript → plak `ttn-decoder.js`.
3. API keys → key met rechten **Read application traffic** en **Write downlink application traffic** (nodig voor de spoelknop).
   Bewaar de key, want TTN toont hem maar één keer.

## 4. Home Assistant

1. Installeren:
   ```bash
   cd /config/custom_components
   git clone https://github.com/Connect-Smart/cs-uc100-rada.git   # bijwerken: git pull
   ```
   Herstart HA. **Overstap van versie 0.2 (`ttn_autosensors`):** verwijder eerst de oude integratie "TTN LoRaWAN auto-sensoren"
   en voeg daarna **CS UC100 Rada** toe; het domein is veranderd.
2. Instellingen → Apparaten & diensten → Integratie toevoegen → **CS UC100 Rada**: cluster, Application ID, API key.
3. ⚙ Configureren:
   - **Devicefilter:** kies alleen de UC100 (bijv. `rada-modbus`); de boxen horen daar automatisch bij.
   - **Spoelen:** spoelduur (standaard 15 min), start na (standaard 2 min), temperatuur (standaard 38 °C, Rada min. 30 °C),
     en per box de **veiligheidsentiteiten**: sloten moeten *op slot*, deur-/bewegingssensoren *uit*.
     Een box zonder veiligheidsentiteiten kan niet vanuit HA gespoeld worden.

Per box (apparaat "Rada box N" onder de UC100): mengkraan-status, water loopt, laatste spoelbeurt, spoelresultaat per tappunt,
spoelstoring, Modbus-verbinding, knoppen **Spoelbeurt starten/stoppen** en de status **Spoelbeurt (HA)**.

### Spoelbeurt starten

De knop gebruikt de duty flush van de Rada zelf (registers 280-285), via UC100 pass-through:
1. Controle: box bereikbaar, geen storing, niet al bezig, laatste spoelbeurt > 24 uur geleden, veiligheidsentiteiten veilig.
   Anders een foutmelding en wordt er niets verstuurd.
2. Downlink 1: Rada-klok gelijkzetten (reg 288-289). Downlink 2: programma STANDARD, starttijd = nu + 2 min (afgerond), duur, temperatuur.
3. De Rada spoelt zelf op de starttijd; valt LoRa weg, dan maakt de Rada de spoelbeurt af.
4. Starttijd + opwarmtijd + duur + 3 min: downlink 3 zet het programma weer **uit**, zodat de Rada niet de volgende dag zelf spoelt.
5. Klaar = nieuwe datum *laatste spoelbeurt*; status wordt *klaar* of *mislukt* (met resultaat). Na 45 min zonder nieuwe datum: *mislukt*.
6. Gaat een veiligheidsentiteit tijdens de spoelbeurt op onveilig: mengkraan uit (reg 4 = 0) en programma uit.
Gebruikt 3 downlinks per spoelbeurt (TTN fair use ~10 per dag per device).

## 5. Risico's en open punten

- **Spoelknop is nog niet op locatie getest.** Gebouwd volgens de Rada-gids; eerste proef met één box en iemand erbij.
- Aannames: pass-through-antwoord komt terug op poort 10; wachttijd 1 dag verhindert een spoelbeurt binnen 24 uur na de vorige;
  `Activation Time` wordt ook gebruikt als het programma net is ingesteld.
- Komt downlink 3 (programma uit) niet aan, dan probeert HA het elke 5 min opnieuw; lukt dat niet, dan spoelt de Rada de volgende dag nog een keer (38 °C, geen verbrandingsrisico).
- **Airtime:** rapport van 11 boxen is ~220 bytes (~0,4 s bij SF7). Interval niet korter dan 30 min (TTN fair use 30 s/dag).
- Na een spoelbeurt vanuit HA staat het spoelprogramma van de box op **UIT**. Een automatisch schema van de Rada zelf
  (standaard: elke 3 dagen om 02:00 zodra het tappunt ENABLED is) wordt daarmee uitgezet.
- Thermische desinfectie wordt bewust niet aangestuurd (vol heet water op alle tappunten).
