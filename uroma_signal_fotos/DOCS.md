# Uroma Signal-Fotos

Signal schickt Fotos in der Benachrichtigung auf Uromas Handy nur klein mit. Bei iPhone-Fotos über 1 MB
schickt es gar kein Bild mit, und die Uroma-Handy-App kommt an Signals eigenen Speicher nicht heran.
Diese App macht den Raspberry Pi zu einem **verknüpften Gerät** von Uromas Signal, so wie Signal am Mac.
Sie bekommt jedes Foto in voller Größe, verkleinert es auf höchstens 2048 Pixel und legt es in ein
**Entwurfs-Release** des Logbuch-Repositorys (`signal-fotos-handy`). Die App auf Uromas Handy (ab Version 18)
holt es dort ab, hängt es an die Nachricht „📷 Foto“ und löscht es auf GitHub.

- Nur Fotos werden weitergegeben. Texte, Sprachnachrichten und Videos bleiben nirgends liegen.
- „Einmal ansehen“-Fotos werden nicht weitergegeben.
- Fotos, die das Handy nach 3 Tagen nicht abgeholt hat, löscht die App auf GitHub.
- Jede Stunde stößt die App die **Logbuch-Prüfung** im Repository an (GitHub-Ereignis `logbuch-pruefen`), denn
  GitHubs eigener Zeitplan lässt viele Läufe ausfallen. Derselbe Schlüssel reicht dafür. Wann zuletzt, steht in
  der Seitenleiste.
- Der Pi braucht nur Verbindungen nach außen (Signal, GitHub). Eine Portfreigabe ist nicht nötig.

## Einrichten

1. **Konfiguration:** Unter `github_token` den Logbuch-Schlüssel eintragen. Das ist derselbe Schlüssel wie im
   Familien-Menü, er muss im Logbuch-Repository schreiben dürfen. Danach die App starten.
2. In der Seitenleiste **„Signal-Fotos“** öffnen und auf **„Verknüpfen“** tippen. Ein QR-Code erscheint.
3. Auf Uromas Handy: Familien-Menü → App-Einstellungen → Nachrichten → **„Signal öffnen“**, dann in
   Signal ⋮ → **Einstellungen → Verknüpfte Geräte → Gerät hinzufügen**, und den QR-Code scannen.
   Dafür muss das Handy den Bildschirm mit dem QR-Code sehen können.
4. Danach steht in der Seitenleiste „verknüpft und empfängt“. Ein Testfoto per Signal schicken: Nach etwa
   einer Minute ist es bei Uroma in voller Größe zu sehen.

## Gut zu wissen

- Ist der Pi aus, kommen die Fotos, sobald er wieder läuft, denn Signal hebt sie bis zu 45 Tage auf.
  Nach **30 Tagen ohne Verbindung** entfernt Signal das verknüpfte Gerät, dann einfach neu verknüpfen.
- In Uromas Signal erscheint der Pi unter „Verknüpfte Geräte“ als **„Uroma-Fotos (Pi)“**. Wird er dort
  entfernt, meldet die Seitenleiste das, und man kann ihn neu verknüpfen.
- Das verknüpfte Gerät könnte alle Signal-Nachrichten von Uroma lesen. Diese App wertet nur Fotos aus.
