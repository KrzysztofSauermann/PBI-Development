# Automatyzacje Power Automate (Windows, bez CI/CD)

W tym katalogu przechowuj wyeksportowane paczki/definicje flow (`.zip`/`.json` z Power Platform Solutions) oraz krótką dokumentację ich konfiguracji.

## Zalecane 3 przepływy startowe

1. **`mailbox-attachments-to-inbox`** — Gdy na **skrzynkę współdzieloną** przyjdzie e-mail z załącznikiem `.xlsx`/`.xlsm`/`.csv`:
   - zapisuje załącznik w SharePoint `00_inbox/<raport>/{yyyyMMdd}_{nazwa}`,
   - OneDrive automatycznie synchronizuje plik na komputer Windows z `SHAREPOINT_SYNC_DIR`.
2. **`sp-inbox-archive-and-notify`** — Gdy nowy plik trafi do `00_inbox/<raport>/` na SharePoint:
   - ignoruje foldery i pliki tymczasowe `~$*` (Trigger Conditions),
   - zapisuje kopię ze znacznikiem czasu w `01_archive/<raport>/YYYY/MM/`,
   - wysyła powiadomienie na Teams (opcjonalnie może uruchomić **Power Automate Desktop** na Windows ze skryptem `scripts\run-pipeline.ps1`; w wariancie prostszym skrypt uruchamia **Harmonogram zadań Windows**).
3. **`pbi-refresh-failure-alert`** — Sprawdza status ostatniego odświeżenia datasetu przez Power BI REST API i wysyła Adaptive Card na Teams w razie błędu.

Szczegółowe wzorce, wyrażenia (`Scope: Try / Catch / Finally`) i checklistę ALM zawiera skill `.agents/skills/power-automate-flows/SKILL.md` oraz `.agents/skills/power-automate-flows/references/bi-flow-patterns.md`.
