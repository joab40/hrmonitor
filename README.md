# hrmonitor


Ett lokalt (offline) HR-monitorverktyg för BLE-pulssensorer med ett enkelt “dashboard”-GUI.
Byggt för att kunna användas vid träning/coachning (t.ex. flera simmare samtidigt) där man vill se puls live och kunna återansluta stabilt när en sensor går ur räckhåll.

**Huvudfil:** `hrm.py`  
**Konfig:** `sensors.csv` (ligger i samma katalog som `hrm.py`)  
**GUI:** PySide6 (Qt)

---

## Vad gör skriptet?

- Skannar och kopplar upp mot **BLE Heart Rate (GATT 0x2A37)**.
- Visar **puls (bpm)** live i GUI.
- Försöker läsa **batteri** (GATT 0x2A19) om sensorn stödjer det.
- Har **”traditionell hard reconnect”**:
  - om pulsen blir **tyst** (ingen HR-notify) i ~10 sekunder → skriptet gör en **disconnect** och försöker ansluta igen via scan → connect → notify.
- Har en enkel konfigurationsvy där du kan:
  - välja/addera sensorer
  - sätta namn/maxpuls
  - välja autoconnect
  - välja avatar (emoji eller bild)

> Fokus är stabilitet och “bara funkar”-återanslutning, inte avancerad BLE-telemetri.

---

## Stödd hårdvara

Detta bör fungera med de flesta sensorer som exponerar standard-tjänsten **Heart Rate** över BLE, t.ex:

- Polar H10
- Polar OH1 / Verity Sense (i BLE-läge)
- Andra BLE HRM som följer standardprofilen

**Viktigt:** Många Polar-enheter kan bara ha *en* aktiv BLE-koppling åt gången.  
Stäng appar som kan hålla anslutningen (t.ex. Polar Flow) när du använder `hrm.py`.

---

## Stödda plattformar

### macOS (primärt mål)
- Rekommenderat: **macOS 13+** (bör fungera även på 12, men det varierar).
- Python: **3.10.x** (t.ex. 3.10.13 via pyenv) är testvänligt.
- Backend: Bleak använder CoreBluetooth på macOS.

**Bluetooth-behörighet krävs:**
- Systeminställningar → Integritet & säkerhet → **Bluetooth**
- Ge Terminal/iTerm (eller din IDE) behörighet.

### Linux/Windows
Borde fungera om Bleak och systemets BLE-stack fungerar, men detta repo är byggt och testat med macOS i fokus.

---

## Installation

Skapa virtuell miljö och installera beroenden:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --upgrade bleak PySide6
