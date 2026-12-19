---
name: power-automate-flows
description: >-
  Guidance for designing, hardening, and operating Power Automate cloud flows
  for Power BI automation: SharePoint file triggers, email attachment archiving,
  dataset refreshes, invoking external Python/CI pipelines, Try/Catch error
  handling, and ALM solutions. Use whenever the user asks about Power Automate,
  flow, automatyzacja, trigger, odświeżanie datasetu, załączniki z maila,
  webhook, Teams alert, or scheduling BI workflows in Microsoft 365.
---

# Power Automate Flows for BI

## 1. Core Design Pattern (`Try / Catch / Finally`)

Structure every production flow using three top-level **Scope** actions:
1. **`Try`**: Business logic (read trigger metadata, archive file, call API/pipeline, refresh dataset).
2. **`Catch`**: Configure *Run after* -> `has failed`, `is skipped`, `has timed out` on `Try`. Extract error details with `result('Try')`, filter to failed actions, post a Teams/email alert containing the deep link to the failing run:
   `concat('https://make.powerautomate.com/environments/', workflow()?['tags']?['environmentName'], '/flows/', workflow()?['name'], '/runs/', workflow()?['run']?['name'])`
3. **`Finally`**: Configure *Run after* -> all 4 states of `Catch`. Perform cleanup, update a SharePoint run-log item, or end with `Terminate (Failed)` if `Catch` ran so run history accurately flags failures.

## 2. Trigger Hygiene

- **Prevent infinite loops**: When updating a SharePoint item/file in a flow triggered by `When a file is created or modified`, add a **Trigger Condition** in Settings (e.g. skip temp Excel lock files starting with `~$`, or ignore edits made by the service account).
- **Ignore temp/incomplete Excel files**:
  - `@not(startsWith(triggerOutputs()?['body/{FilenameWithExtension}'], '~$'))`
  - `@not(equals(triggerOutputs()?['body/{IsFolder}'], true))`
- **Concurrency & debouncing**: Enable *Concurrency Control* (degree `1`) when writing to shared output files or triggering a Power BI refresh that should not overlap.

## 3. Refreshing Power BI Safely

- Watch license limits for the standard Power BI connector: **8 scheduled/API refreshes/day** on Pro (via `Refresh a dataset`), **48/day** on PPU/Fabric/Premium; enhanced refresh REST API supports table/partition-level refreshes on Premium/PPU/Fabric without consuming standard 8-slot schedules where applicable.
- Note that `Refresh a dataset` is **asynchronous** — it returns `202 Accepted` immediately. If you need completion status before notifying users, poll the Power BI REST API refresh history or use an HTTP/webhook step with `Do Until` (set explicit count & timeout limits).

## 4. Bridging Power Automate to `pbi` CLI (Windows, No CI/CD)

Power Automate should orchestrate M365 events; Python (`pbi` CLI) should perform complex data transformations:
- **Primary pattern (OneDrive `local_sync` + Windows Task Scheduler):** Power Automate saves incoming email attachments or SharePoint uploads into `00_inbox/<report>/` (and archives a timestamped copy to `01_archive/`). OneDrive syncs the file to Windows automatically, and Task Scheduler runs `scripts/run-pipeline.ps1 -Pipeline <report>` (or `-All`) on a schedule.
- **Event-driven on Windows:** Use **Power Automate Desktop** (attended/unattended) to launch `scripts/run-pipeline.ps1` right after a file lands.
- **Future cloud option (if CI/CD is added later):** GitHub Actions `repository_dispatch`, Azure DevOps pipeline, or Azure Container Apps Jobs.

## 5. ALM & Maintainability

- Always build flows inside a **Power Platform Solution** (never "My Flows" only for shared BI).
- Use **Connection References** (bound to a dedicated service account, not a personal user) and **Environment Variables** for SharePoint site URLs, folder paths, workspace IDs, and Teams channel IDs.
- Name every action clearly (`HTTP - Dispatch GitHub Pipeline`, `SP - Copy to Archive`) — never leave `Compose 4` or `HTTP 2`.
- Store exported flow ZIPs/JSONs and runbooks under `automations/power-automate/`.

## 6. Reference Blueprints

Read [bi-flow-patterns.md](./references/bi-flow-patterns.md) for concrete step-by-step blueprints covering SharePoint-to-CLI orchestration, email attachment ingestion, and refresh-failure alerting.
