#!/usr/bin/env python3
"""
Uroma Signal-Fotos (Home-Assistant-App auf dem Raspberry Pi).

Signal schickt Fotos in der Benachrichtigung auf Uromas Handy nur klein oder gar nicht mit – die
Uroma-Handy-App kommt an Signals eigenen Speicher nicht heran. Deshalb ist dieser Pi ein
„verknüpftes Gerät“ von Uromas Signal (wie Signal am Mac): signal-cli bekommt jede Nachricht mit,
und Fotos (nur Fotos – Texte werden weder gespeichert noch weitergegeben) legt diese App
verkleinert als Datei in einem Entwurfs-Release des Logbuch-Repositorys ab
(„signal-fotos-<ordner>“, Dateien „<Sendezeit>_<Nr>-<Anzahl>_<Nummer>.jpg“).
Die App auf dem Handy holt sie dort ab, hängt sie an die Nachricht „📷 Foto“ und löscht sie.

Nebenbei stößt sie jede Stunde die Logbuch-Prüfung des Repositorys an (GitHub Actions): GitHubs eigener
Zeitplan lässt die meisten Läufe ausfallen.

Der Pi braucht nur Verbindungen nach außen (Signal-Server, GitHub) – keine Portfreigabe.
Bedienung über die Seitenleiste von Home Assistant („Signal-Fotos“): Verknüpfen mit QR-Code, Zustand.
"""
import calendar
import html
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = os.environ.get("DATA_DIR", "/data")
SIGNAL_DIR = os.path.join(DATA, "signal-cli")
WARTESCHLANGE = os.path.join(DATA, "warteschlange")
OPTIONEN = os.path.join(DATA, "options.json")
SIGNAL_CLI = os.environ.get("SIGNAL_CLI", "signal-cli")
API = os.environ.get("GITHUB_API", "https://api.github.com")
UPLOADS = os.environ.get("GITHUB_UPLOADS", "https://uploads.github.com")
PORT = int(os.environ.get("PORT", "8099"))
# Nur der Home-Assistant-Ingress (und lokal zum Testen) darf die Seite sehen
ERLAUBTE_ADRESSEN = set(os.environ.get("ERLAUBTE_ADRESSEN", "172.30.32.2,127.0.0.1,::1").split(","))
GERAETENAME = "Uroma-Fotos (Pi)"
PRUEFUNG_ABSTAND = int(os.environ.get("PRUEFUNG_ABSTAND", "3600"))  # Logbuch-Prüfung anstoßen, in Sekunden
PRUEFUNG_NOCHMAL = int(os.environ.get("PRUEFUNG_NOCHMAL", "300"))  # nach einem Fehler
ASSET_MAX_ALTER = 3 * 24 * 3600  # Fotos, die das Handy nach 3 Tagen nicht geholt hat, wegräumen

os.makedirs(SIGNAL_DIR, exist_ok=True)
os.makedirs(WARTESCHLANGE, exist_ok=True)

optionen = {}
try:
    with open(OPTIONEN, encoding="utf-8") as f:
        optionen = json.load(f)
except FileNotFoundError:
    pass
TOKEN = (optionen.get("github_token") or os.environ.get("GITHUB_TOKEN") or "").strip()
REPO = optionen.get("repository") or "Jannek-hub1/uroma-handy-logbuch"
ORDNER = optionen.get("ordner") or "handy"
MAX_KANTE = int(optionen.get("max_kante") or 2048)
RELEASE_NAME = f"signal-fotos-{ORDNER}"

zustand = {
    "start": time.time(),
    "nummer": None,
    "link_uri": None,
    "verknuepfen_laeuft": False,
    "signal_laeuft": False,
    "github": "noch nicht geprüft",
    "fotos": 0,
    "zuletzt": None,
    "pruefung": None,
    "pruefung_fehler": None,
}
protokoll = deque(maxlen=60)
weckruf = threading.Event()  # neue Datei in der Warteschlange
sperre = threading.Lock()


def log(text):
    zeile = time.strftime("%d.%m. %H:%M:%S ") + text
    protokoll.append(zeile)
    print(zeile, flush=True)


# --------------------------------------------------------------------------------------------------
# Signal
# --------------------------------------------------------------------------------------------------

def konto():
    """Nummer des verknüpften Kontos oder None."""
    try:
        with open(os.path.join(SIGNAL_DIR, "data", "accounts.json"), encoding="utf-8") as f:
            konten = json.load(f).get("accounts") or []
        for k in konten:
            if k.get("number"):
                return k["number"]
    except (FileNotFoundError, ValueError):
        pass
    return None


def verknuepfen():
    """signal-cli link: liefert sofort den sgnl://-Link (→ QR-Code) und wartet, bis er gescannt ist."""
    if zustand["verknuepfen_laeuft"]:
        return
    zustand["verknuepfen_laeuft"] = True
    try:
        for versuch in range(3):  # ein QR-Code gilt nur ein paar Minuten
            p = subprocess.Popen(
                [SIGNAL_CLI, "--config", SIGNAL_DIR, "link", "-n", GERAETENAME],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
            )
            erste = p.stdout.readline().strip()
            if erste.startswith("sgnl://"):
                zustand["link_uri"] = erste
                log("QR-Code zum Verknüpfen bereit")
            aus, fehler = p.communicate()
            zustand["link_uri"] = None
            if p.returncode == 0 and konto():
                zustand["nummer"] = konto()
                log("Verknüpft mit Uromas Signal (" + verdeckt(zustand["nummer"]) + ")")
                threading.Thread(target=empfangen, daemon=True).start()
                return
            log("Verknüpfen abgebrochen: " + letzte_zeile(fehler or aus))
            time.sleep(3)
        log("Kein QR-Code gescannt – zum Weitermachen auf „Verknüpfen“ tippen")
    finally:
        zustand["verknuepfen_laeuft"] = False
        zustand["link_uri"] = None


def empfangen():
    """signal-cli jsonRpc läuft dauerhaft und meldet jede eingehende Nachricht als JSON-Zeile."""
    if zustand["signal_laeuft"]:
        return
    pause = 5
    while True:
        nummer = konto()
        if not nummer:
            log("Kein verknüpftes Konto mehr – bitte neu verknüpfen")
            zustand["nummer"] = None
            return
        zustand["nummer"] = nummer
        zustand["signal_laeuft"] = True
        gestartet = time.time()
        p = subprocess.Popen(
            [SIGNAL_CLI, "--config", SIGNAL_DIR, "-a", nummer, "jsonRpc",
             "--ignore-stories", "--ignore-avatars", "--ignore-stickers"],
            stdin=subprocess.PIPE,  # offen lassen: bei Dateiende beendet sich signal-cli
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        fehlerzeilen = deque(maxlen=20)
        threading.Thread(target=stderr_lesen, args=(p, fehlerzeilen), daemon=True).start()
        log("Signal empfängt")
        for zeile in p.stdout:
            try:
                nachricht = json.loads(zeile)
            except ValueError:
                continue
            if nachricht.get("method") != "receive":
                continue
            params = nachricht.get("params") or {}
            umschlag = params.get("envelope") or (params.get("result") or {}).get("envelope")
            if umschlag:
                try:
                    verarbeiten(umschlag)
                except Exception:
                    log("Fehler beim Verarbeiten einer Nachricht: " + letzte_zeile(traceback.format_exc()))
        p.wait()
        zustand["signal_laeuft"] = False
        grund = " / ".join(list(fehlerzeilen)[-2:])
        log(f"Signal beendet (Code {p.returncode}): {grund}")
        if re.search(r"not registered|Authorization failed|unregistered|deleted", grund, re.I):
            log("Uromas Signal hat dieses Gerät wohl entfernt – in der Seitenleiste neu verknüpfen")
        pause = 5 if time.time() - gestartet > 300 else min(pause * 2, 600)
        time.sleep(pause)


def stderr_lesen(p, fehlerzeilen):
    for zeile in p.stderr:
        zeile = zeile.strip()
        if zeile:
            fehlerzeilen.append(zeile[-300:])
            if " ERROR " in zeile or "Exception" in zeile:
                print("signal-cli: " + zeile[-300:], flush=True)


def anhang_datei(anhang_id):
    ordner = os.path.join(SIGNAL_DIR, "attachments")
    pfad = os.path.join(ordner, anhang_id)
    if os.path.isfile(pfad):
        return pfad
    try:
        for name in os.listdir(ordner):
            if name.startswith(anhang_id):
                return os.path.join(ordner, name)
    except FileNotFoundError:
        pass
    return None


def verarbeiten(umschlag):
    """Eine eingehende Nachricht: nur Fotos interessieren. Texte bleiben nirgends liegen."""
    dm = umschlag.get("dataMessage")
    if not dm:
        return
    anhaenge = dm.get("attachments") or []
    try:
        if dm.get("viewOnce"):
            return  # „Einmal ansehen“ – nicht weitergeben
        fotos = [a for a in anhaenge if (a.get("contentType") or "").lower().startswith("image/")
                 and (a.get("contentType") or "").lower() != "image/gif"]
        if not fotos:
            return
        zeit = int(dm.get("timestamp") or umschlag.get("timestamp"))
        nummer = umschlag.get("sourceNumber") or ""
        name = umschlag.get("sourceName") or ""
        gruppe = (dm.get("groupInfo") or {}).get("groupName") or ""
        for nr, a in enumerate(fotos, 1):
            datei = anhang_datei(a.get("id") or "")
            if not datei:
                log(f"Foto {nr}/{len(fotos)} von {name or 'Unbekannt'}: Datei fehlt (noch nicht geladen?)")
                continue
            inhalt = verkleinern(datei, a.get("contentType") or "")
            if inhalt is None:
                continue
            ziffern = re.sub(r"\D", "", nummer) or "x"
            basis = f"{zeit}_{nr}-{len(fotos)}_{ziffern}"
            with open(os.path.join(WARTESCHLANGE, basis + ".json"), "w", encoding="utf-8") as f:
                json.dump({"name": name, "gruppe": gruppe}, f, ensure_ascii=False)
            with open(os.path.join(WARTESCHLANGE, basis + ".jpg.tmp"), "wb") as f:
                f.write(inhalt)
            os.replace(os.path.join(WARTESCHLANGE, basis + ".jpg.tmp"), os.path.join(WARTESCHLANGE, basis + ".jpg"))
            log(f"Foto {nr}/{len(fotos)} von {name or 'Unbekannt'}" + (f" in {gruppe}" if gruppe else "")
                + f" angenommen ({len(inhalt) // 1024} KB)")
        weckruf.set()
    finally:
        # Signal-Anhänge nicht auf dem Pi sammeln – auch Videos/Sprachnachrichten nicht
        for a in anhaenge:
            pfad = anhang_datei(a.get("id") or "") if a.get("id") else None
            if pfad:
                try:
                    os.remove(pfad)
                except OSError:
                    pass


def verkleinern(pfad, typ):
    """Auf höchstens MAX_KANTE Pixel, richtig gedreht, als JPEG – spart Uromas mobile Daten."""
    try:
        from PIL import Image, ImageOps
        with Image.open(pfad) as bild:
            bild = ImageOps.exif_transpose(bild)
            if bild.mode != "RGB":
                bild = bild.convert("RGB")
            bild.thumbnail((MAX_KANTE, MAX_KANTE))
            puffer = io.BytesIO()
            bild.save(puffer, "JPEG", quality=85, optimize=True)
            return puffer.getvalue()
    except Exception as e:
        if typ.lower() in ("image/jpeg", "image/jpg"):
            with open(pfad, "rb") as f:
                return f.read()
        log(f"Foto ({typ}) lässt sich nicht umwandeln – übersprungen: {e}")
        return None


# --------------------------------------------------------------------------------------------------
# GitHub (Entwurfs-Release im Logbuch-Repository)
# --------------------------------------------------------------------------------------------------

def github(methode, url, daten=None, typ="application/json"):
    kopf = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "uroma-signal-fotos",
    }
    if daten is not None:
        kopf["Content-Type"] = typ
    anfrage = urllib.request.Request(url, data=daten, method=methode, headers=kopf)
    try:
        with urllib.request.urlopen(anfrage, timeout=120) as antwort:
            return antwort.status, antwort.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


release_id = None


def release():
    """Id des Entwurfs-Release „signal-fotos-<ordner>“ – wird beim ersten Mal angelegt."""
    global release_id
    if release_id:
        return release_id
    seite = 1
    while True:
        code, text = github("GET", f"{API}/repos/{REPO}/releases?per_page=100&page={seite}")
        if code != 200:
            raise RuntimeError(f"Releases lesen: GitHub antwortet {code} {text[:200]!r}")
        liste = json.loads(text)
        for r in liste:
            if r.get("name") == RELEASE_NAME:
                release_id = r["id"]
                return release_id
        if len(liste) < 100:
            break
        seite += 1
    code, text = github("POST", f"{API}/repos/{REPO}/releases", json.dumps({
        "tag_name": RELEASE_NAME,
        "name": RELEASE_NAME,
        "draft": True,
        "body": "Zwischenablage für Signal-Fotos an Uroma (App „Uroma Signal-Fotos“ auf dem Pi). "
                "Das Handy holt die Fotos ab und löscht sie hier. Bitte nicht veröffentlichen oder löschen.",
    }).encode())
    if code != 201:
        raise RuntimeError(f"Release anlegen: GitHub antwortet {code} {text[:200]!r}")
    release_id = json.loads(text)["id"]
    log(f"Entwurfs-Release {RELEASE_NAME} angelegt")
    return release_id


def hochladen():
    """Alles aus der Warteschlange hochladen. Klappt es nicht, bleibt die Datei und es geht später weiter."""
    global release_id
    if not TOKEN:
        zustand["github"] = "Kein GitHub-Schlüssel eingetragen (Konfiguration der App)"
        return
    for name in sorted(os.listdir(WARTESCHLANGE)):
        if not name.endswith(".jpg"):
            continue
        basis = name[:-4]
        pfad = os.path.join(WARTESCHLANGE, name)
        meta = {}
        try:
            with open(os.path.join(WARTESCHLANGE, basis + ".json"), encoding="utf-8") as f:
                meta = json.load(f)
        except (FileNotFoundError, ValueError):
            pass
        etikett = meta.get("name") or ""
        if meta.get("gruppe"):
            etikett += " in " + meta["gruppe"]
        with open(pfad, "rb") as f:
            inhalt = f.read()
        rid = release()
        url = f"{UPLOADS}/repos/{REPO}/releases/{rid}/assets?" + urllib.parse.urlencode(
            {"name": name, "label": etikett[:120] or name})
        code, text = github("POST", url, inhalt, "image/jpeg")
        if code == 404:
            release_id = None  # Release gelöscht? Beim nächsten Mal neu anlegen
        if code == 201 or (code == 422 and b"already_exists" in text):
            for weg in (pfad, os.path.join(WARTESCHLANGE, basis + ".json")):
                try:
                    os.remove(weg)
                except OSError:
                    pass
            zustand["fotos"] += 1
            zustand["zuletzt"] = time.time()
            zustand["github"] = "in Ordnung"
            log(f"Foto hochgeladen ({len(inhalt) // 1024} KB) – das Handy holt es ab")
        else:
            zustand["github"] = f"Fehler {code}"
            raise RuntimeError(f"Hochladen: GitHub antwortet {code} {text[:200]!r}")


def aufraeumen():
    """Fotos, die das Handy nach 3 Tagen nicht geholt hat, aus dem Release löschen."""
    if not TOKEN:
        return
    rid = release()
    code, text = github("GET", f"{API}/repos/{REPO}/releases/{rid}/assets?per_page=100")
    if code != 200:
        return
    jetzt = time.time()
    alt = 0
    for a in json.loads(text):
        erstellt = calendar.timegm(time.strptime(a["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
        if jetzt - erstellt > ASSET_MAX_ALTER:
            if github("DELETE", f"{API}/repos/{REPO}/releases/assets/{a['id']}")[0] == 204:
                alt += 1
    if alt:
        log(f"{alt} alte(s) Foto(s) gelöscht, die das Handy nicht abgeholt hat")
    # Liegengebliebene Signal-Anhänge (z. B. nach einem Absturz) wegräumen
    ordner = os.path.join(SIGNAL_DIR, "attachments")
    if os.path.isdir(ordner):
        for name in os.listdir(ordner):
            pfad = os.path.join(ordner, name)
            if jetzt - os.path.getmtime(pfad) > 24 * 3600:
                try:
                    os.remove(pfad)
                except OSError:
                    pass


def github_pruefen():
    if not TOKEN:
        zustand["github"] = "Kein GitHub-Schlüssel eingetragen (Konfiguration der App)"
        return
    code, _ = github("GET", f"{API}/repos/{REPO}")
    zustand["github"] = "in Ordnung" if code == 200 else (
        "Schlüssel ungültig" if code == 401 else f"Repository nicht erreichbar ({code})")


def pruefung_anstossen():
    """Startet den Workflow „Logbuch prüfen“ über repository_dispatch. Dafür reicht dem Schlüssel
    „Contents: write“, das er für die Fotos ohnehin hat."""
    code, text = github("POST", f"{API}/repos/{REPO}/dispatches",
                        json.dumps({"event_type": "logbuch-pruefen"}).encode())
    if code != 204:
        raise RuntimeError(f"GitHub antwortet {code} {text[:200]!r}")


def pruefung_schleife():
    while TOKEN:
        try:
            pruefung_anstossen()
            if zustand["pruefung"] is None or zustand["pruefung_fehler"]:
                log("Logbuch-Prüfung angestoßen (ab jetzt stündlich)")
            zustand["pruefung"] = time.time()
            zustand["pruefung_fehler"] = None
            pause = PRUEFUNG_ABSTAND
        except Exception as e:
            fehler = letzte_zeile(str(e))
            if fehler != zustand["pruefung_fehler"]:  # nicht alle 5 Minuten dieselbe Zeile
                log("Logbuch-Prüfung nicht angestoßen: " + fehler)
            zustand["pruefung_fehler"] = fehler
            pause = PRUEFUNG_NOCHMAL
        time.sleep(pause)


def pruefung_text():
    if zustand["pruefung_fehler"]:
        return "schlecht", "nicht angestoßen: " + zustand["pruefung_fehler"]
    if zustand["pruefung"]:
        return "gut", "zuletzt angestoßen " + time.strftime("%d.%m. %H:%M", time.localtime(zustand["pruefung"]))
    return "", "noch nicht angestoßen"


def hochlade_schleife():
    naechstes_aufraeumen = 0
    while True:
        try:
            if time.time() > naechstes_aufraeumen:
                github_pruefen()
                aufraeumen()
                naechstes_aufraeumen = time.time() + 3600
            hochladen()
            pause = 300
        except Exception as e:
            log("GitHub: " + letzte_zeile(str(e)))
            pause = 60
        weckruf.wait(pause)
        weckruf.clear()


# --------------------------------------------------------------------------------------------------
# Seite in der Home-Assistant-Seitenleiste (Ingress)
# --------------------------------------------------------------------------------------------------

def verdeckt(nummer):
    return (nummer[:5] + " … " + nummer[-2:]) if nummer and len(nummer) > 7 else (nummer or "")


def letzte_zeile(text):
    zeilen = [z.strip() for z in (text or "").strip().splitlines() if z.strip()]
    return zeilen[-1][-300:] if zeilen else "ohne Meldung"


def qr_svg(text):
    import qrcode
    import qrcode.image.svg
    bild = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=12, border=2)
    puffer = io.BytesIO()
    bild.save(puffer)
    return puffer.getvalue()


SEITE = """<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{refresh}
<title>Uroma Signal-Fotos</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;margin:0;padding:24px;background:#f6f6f4;color:#1c1c1c}}
main{{max-width:760px;margin:0 auto}} h1{{font-size:1.5rem;margin:0 0 16px}}
.karte{{background:#fff;border-radius:12px;padding:18px 20px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
dl{{display:grid;grid-template-columns:max-content 1fr;gap:6px 16px;margin:0}} dt{{color:#666}} dd{{margin:0}}
.gut{{color:#1b7a3a;font-weight:600}} .schlecht{{color:#b3261e;font-weight:600}}
button{{font:inherit;padding:10px 18px;border-radius:8px;border:0;background:#3a5ccc;color:#fff;cursor:pointer}}
pre{{white-space:pre-wrap;font-size:.85rem;margin:0;color:#333}} img{{width:300px;max-width:100%;background:#fff}}
ol{{padding-left:20px}} li{{margin:4px 0}}
</style></head><body><main>
<h1>Uroma Signal-Fotos</h1>
{inhalt}
<div class="karte"><h2 style="font-size:1.1rem;margin-top:0">Protokoll</h2><pre>{protokoll}</pre></div>
</main></body></html>"""


def seite():
    nummer = zustand["nummer"]
    pruefung_klasse, pruefung = pruefung_text()
    teile = []
    if nummer:
        teile.append(f"""<div class="karte"><dl>
<dt>Signal</dt><dd class="{'gut' if zustand['signal_laeuft'] else 'schlecht'}">
{'verknüpft und empfängt' if zustand['signal_laeuft'] else 'verknüpft, startet gerade (neu)'}</dd>
<dt>Konto</dt><dd>{html.escape(verdeckt(nummer))}</dd>
<dt>GitHub</dt><dd class="{'gut' if zustand['github'] == 'in Ordnung' else 'schlecht'}">{html.escape(zustand['github'])}</dd>
<dt>Logbuch-Prüfung</dt><dd class="{pruefung_klasse}">{html.escape(pruefung)}</dd>
<dt>Ablage</dt><dd>{html.escape(REPO)} → Entwurfs-Release {html.escape(RELEASE_NAME)}</dd>
<dt>Fotos weitergegeben</dt><dd>{zustand['fotos']} seit dem Start{
    ' (zuletzt ' + time.strftime('%d.%m. %H:%M', time.localtime(zustand['zuletzt'])) + ')' if zustand['zuletzt'] else ''}</dd>
<dt>Warten auf GitHub</dt><dd>{len([n for n in os.listdir(WARTESCHLANGE) if n.endswith('.jpg')])}</dd>
</dl></div>""")
    elif zustand["link_uri"]:
        teile.append("""<div class="karte"><h2 style="font-size:1.1rem;margin-top:0">Mit Uromas Signal verknüpfen</h2>
<ol><li>Auf Uromas Handy Signal öffnen (Kiosk vorher im Familien-Menü pausieren).</li>
<li>Oben rechts ⋮ → <b>Einstellungen → Verknüpfte Geräte → Gerät hinzufügen</b>.</li>
<li>Diesen QR-Code mit Uromas Handy scannen.</li></ol>
<img src="qr.svg" alt="QR-Code"><p>Der Code gilt ein paar Minuten und erneuert sich dann von selbst.</p></div>""")
    elif zustand["verknuepfen_laeuft"]:
        teile.append('<div class="karte">QR-Code wird vorbereitet …</div>')
    else:
        teile.append("""<div class="karte"><p>Noch nicht mit Uromas Signal verknüpft.</p>
<form method="post" action="verknuepfen"><button>Verknüpfen (QR-Code zeigen)</button></form></div>""")
    if not TOKEN:
        teile.append('<div class="karte schlecht">Kein GitHub-Schlüssel eingetragen – unter Einstellungen → Apps → '
                     'Uroma Signal-Fotos → Konfiguration eintragen und die App neu starten.</div>')
    aktualisieren = '<meta http-equiv="refresh" content="5">' if (zustand["link_uri"] or zustand["verknuepfen_laeuft"]) \
        else '<meta http-equiv="refresh" content="60">'
    return SEITE.format(refresh=aktualisieren, inhalt="\n".join(teile),
                        protokoll=html.escape("\n".join(reversed(protokoll))))


class Seite(BaseHTTPRequestHandler):
    def erlaubt(self):
        if self.client_address[0] in ERLAUBTE_ADRESSEN:
            return True
        self.send_error(403)
        return False

    def senden(self, code, inhalt, typ):
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(inhalt)))
        self.end_headers()
        self.wfile.write(inhalt)

    def do_GET(self):
        if not self.erlaubt():
            return
        pfad = urllib.parse.urlparse(self.path).path
        if pfad.endswith("/qr.svg"):
            if not zustand["link_uri"]:
                return self.send_error(404)
            return self.senden(200, qr_svg(zustand["link_uri"]), "image/svg+xml")
        self.senden(200, seite().encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):
        if not self.erlaubt():
            return
        if urllib.parse.urlparse(self.path).path.endswith("/verknuepfen") and not konto():
            threading.Thread(target=verknuepfen, daemon=True).start()
            time.sleep(0.5)
        self.send_response(303)
        self.send_header("Location", "./")
        self.end_headers()

    def log_message(self, *args):
        pass  # keine Zugriffszeilen im Protokoll


def main():
    log(f"Start: Ablage {REPO} / {RELEASE_NAME}, Fotos bis {MAX_KANTE} px")
    threading.Thread(target=hochlade_schleife, daemon=True).start()
    threading.Thread(target=pruefung_schleife, daemon=True).start()
    if konto():
        threading.Thread(target=empfangen, daemon=True).start()
    else:
        log("Noch nicht verknüpft – in der Seitenleiste „Signal-Fotos“ auf „Verknüpfen“ tippen")
    ThreadingHTTPServer(("0.0.0.0", PORT), Seite).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
