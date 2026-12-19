# BI Flow Blueprints

## Pattern A: SharePoint File Drop -> Archive -> Local Sync / `pbi` CLI (Windows, No CI/CD)

1. **Trigger**: `When a file is created (properties only)` on `00_inbox/sales/`.
   - Trigger conditions: ignore folders and `~$` lock files; optionally filter `.xlsx`/`.csv`.
2. **Scope `Try`**:
   - Archive a timestamped copy to `01_archive/sales/YYYY/MM/{yyyyMMdd_HHmmss}_{FilenameWithExtension}`.
   - OneDrive automatically syncs the file in `00_inbox/sales/` to the Windows machine running `scripts\run-pipeline.ps1 -Pipeline sales` via **Windows Task Scheduler** (or optionally invoke **Power Automate Desktop** to run the script immediately).
   - Post a short summary card to Teams channel `#bi-ops` (optional).
3. **Scope `Catch`**:
   - Post a Teams alert with the failing run link and error extracted from `result('Try')`.
   - Optionally copy the offending file to `99_rejected/sales/`.

## Pattern B: Outlook Email Attachment -> SharePoint `00_inbox`

1. **Trigger**: `When a new email arrives in a shared mailbox (V2)` (prefer shared mailbox over personal inbox!).
   - Filter: `Has Attachments = Yes`, `Include Attachments = Yes`, optional `Subject Filter` or `From`.
2. **Loop (`Apply to each` attachment)**:
   - Condition: `Attachment Is Inline = false` AND extension in `['xlsx', 'xlsm', 'csv']`.
   - `Create file` in SharePoint `00_inbox/<report>/{yyyyMMdd}_{Attachment Name}`.
   - Mark email as read and move to `Processed` subfolder (or `Failed` in `Catch`).
3. Let **Pattern A** handle archiving, processing, and refresh so ingestion and processing stay decoupled.

## Pattern C: Scheduled Refresh Failure Alert

1. **Trigger**: `Recurrence` (e.g. every day after expected refresh window) OR triggered directly from the end of CI/ETL via webhook.
2. Query Power BI REST API `/groups/{groupId}/datasets/{datasetId}/refreshes?$top=1`.
3. If `status == 'Failed'`, parse `serviceExceptionJson` and send an Adaptive Card to Teams with dataset name, start time, error code, and owner tag.
