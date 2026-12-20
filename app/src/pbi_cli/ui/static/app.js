(() => {
  const CSRF = document.querySelector('meta[name="pbi-csrf-token"]')?.content || '';
  const state = {
    overview: null,
    files: null,
    sqlite: null,
    activeLayer: 'raw',
    inspectedPath: null,
    spSubpath: '',
  };

  // ---------- Helpers ----------
  function esc(val) {
    return String(val ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  }

  function toast(msg, kind = 'ok') {
    const region = document.getElementById('toastRegion');
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = msg;
    region.appendChild(el);
    setTimeout(() => el.remove(), 4800);
  }

  async function api(url, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (opts.method && opts.method !== 'GET') {
      headers['X-PBI-Token'] = CSRF;
    }
    if (opts.json !== undefined) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const res = await fetch(url, { ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function setBusy(btn, busy, label) {
    if (!btn) return;
    if (busy) {
      btn.dataset.origText = btn.textContent;
      btn.disabled = true;
      btn.textContent = label || 'Przetwarzanie...';
    } else {
      btn.disabled = false;
      if (btn.dataset.origText) btn.textContent = btn.dataset.origText;
    }
  }

  function renderPreviewTable(preview) {
    if (!preview || !preview.columns?.length) {
      return '<p class="hint">Brak wierszy do wyświetlenia.</p>';
    }
    const headers = preview.columns.map((c) => `<th>${esc(c.name)}<br><small>${esc(c.dtype)}</small></th>`).join('');
    const rows = (preview.sample_rows || []).map((r) => {
      const tds = preview.columns.map((c) => `<td>${esc(r[c.name] ?? '')}</td>`).join('');
      return `<tr>${tds}</tr>`;
    }).join('');
    return `
      <div class="meta-bar">
        <span class="badge badge-teal">Wiersze: ${preview.rows_total}</span>
        <span class="badge badge-slate">Kolumny: ${preview.cols_total}</span>
        <span class="hint" style="margin:0">Próbka pierwszych ${preview.sample_rows.length} wierszy</span>
      </div>
      <div class="table-wrap"><table><thead><tr>${headers}</tr></thead><tbody>${rows}</tbody></table></div>
    `;
  }

  function renderPipelineResult(res) {
    const badgeCls = res.status === 'ok' ? 'badge-teal' : (res.status === 'dry_run' ? 'badge-slate' : 'badge-crimson');
    const dsRows = (res.datasets || []).map((ds) => {
      const dsBadge = ds.status === 'ok' ? 'badge-teal' : (ds.status === 'skipped' || ds.status === 'dry_run' ? 'badge-amber' : 'badge-crimson');
      const outputsHtml = (ds.outputs || []).map((out) => {
        const rel = out.includes('data/') ? out.slice(out.indexOf('data/')) : out;
        return `<div><code>${esc(rel)}</code> <a class="btn btn-sm" href="/api/download?path=${encodeURIComponent(rel)}">Pobierz</a></div>`;
      }).join('');
      const auditHtml = (ds.audit || []).length
        ? `<ul class="audit-list">${ds.audit.map((a) => `<li>[${esc(a.step)}] ${esc(a.message)}</li>`).join('')}</ul>`
        : '';
      return `
        <tr>
          <td><strong>${esc(ds.name)}</strong></td>
          <td><span class="badge ${dsBadge}">${esc(ds.status)}</span></td>
          <td>${ds.rows_in} → ${ds.rows_out}</td>
          <td>${ds.duration_ms} ms</td>
          <td>${ds.error ? `<span style="color:var(--crimson)">${esc(ds.error)}</span>` : outputsHtml}${auditHtml}</td>
        </tr>
      `;
    }).join('');

    return `
      <div style="margin-block-end:0.9rem">
        <div class="meta-bar">
          <strong>${esc(res.pipeline)}</strong>
          <span class="badge ${badgeCls}">${esc(res.status)}</span>
          <span class="hint" style="margin:0">run_id: <code>${esc(res.run_id)}</code></span>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Dataset</th><th>Status</th><th>Wiersze</th><th>Czas</th><th>Wyjścia / Audyt / Błąd</th></tr></thead>
            <tbody>${dsRows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function showLastRun(title, html) {
    const card = document.getElementById('lastRunCard');
    document.getElementById('lastRunTitle').textContent = title;
    document.getElementById('lastRunBody').innerHTML = html;
    card.hidden = false;
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  // ---------- Tabs ----------
  const tabBtns = Array.from(document.querySelectorAll('.tab-btn'));
  const tabPanels = Array.from(document.querySelectorAll('.panel'));

  function switchTab(name) {
    tabBtns.forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
    tabPanels.forEach((p) => {
      p.hidden = p.id !== `panel-${name}`;
    });
    if (name === 'settings') loadSharePointLocal();
    if (name === 'join-db') loadSqlite();
    if (name === 'logs') loadActionLogsAndStats();
  }

  tabBtns.forEach((btn, idx) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    btn.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowRight') {
        const next = tabBtns[(idx + 1) % tabBtns.length];
        next.focus();
        switchTab(next.dataset.tab);
      } else if (e.key === 'ArrowLeft') {
        const prev = tabBtns[(idx - 1 + tabBtns.length) % tabBtns.length];
        prev.focus();
        switchTab(prev.dataset.tab);
      }
    });
  });

  // ---------- Load & Render Overview ----------
  async function loadOverview() {
    const data = await api('/api/overview');
    state.overview = data;

    document.getElementById('workspaceMeta').textContent =
      `${data.project_root} · Python ${data.python} (${data.platform}) · pbi ${data.version}`;

    const stats = [
      { num: data.reports.length, lbl: 'Raporty w app/reports/', cls: '' },
      { num: data.recipes.length, lbl: 'Przepisy transformacji (app/recipes/)', cls: 'teal' },
      { num: data.sqlite.exists ? `${data.sqlite.tables_count} tab.` : 'Brak', lbl: `SQLite (${data.sqlite.size_kb} KB)`, cls: 'slate' },
      { num: data.env.sharepoint_sync_status.exists ? 'Połączony' : 'Nieustawiony', lbl: 'SharePoint OneDrive sync', cls: data.env.sharepoint_sync_status.exists ? 'teal' : '' },
    ];
    document.getElementById('statsRow').innerHTML = stats.map((s) => `
      <div class="stat-box ${s.cls}">
        <div class="stat-num">${esc(s.num)}</div>
        <div class="stat-lbl">${esc(s.lbl)}</div>
      </div>
    `).join('');

    // Reports cards
    const reportsHtml = data.reports.map((r) => {
      const pbipHtml = r.pbip ? `
        <div class="pbip-box">
          <div class="btn-row" style="justify-content:space-between">
            <span><strong>.pbip:</strong> ${r.pbip.tables_count} tabel · ${r.pbip.measures_count} miar · ${r.pbip.pages_count} stron</span>
            <span class="badge ${r.pbip.valid ? 'badge-teal' : 'badge-crimson'}">${r.pbip.valid ? 'TMDL/PBIR OK' : `${r.pbip.errors.length} błędów`}</span>
          </div>
          <div class="pbip-param-row">
            <input type="text" data-pbip-param="${esc(r.name)}" value="${esc(r.pbip.parameters?.pDataRoot || '')}" placeholder="Ścieżka pDataRoot">
            <button type="button" class="btn btn-sm" data-save-pbip-param="${esc(r.name)}">Zapisz pDataRoot</button>
          </div>
        </div>
      ` : '<div class="hint">Brak projektu .pbip</div>';

      return `
        <article class="card">
          <div class="card-head">
            <h3>${esc(r.name)}</h3>
            <span class="badge badge-slate">${r.raw_files.length} raw · ${r.curated_files.length} curated</span>
          </div>
          ${r.description ? `<p class="hint">${esc(r.description)}</p>` : ''}
          <div class="report-meta">
            <div><strong>Wejście:</strong> <code>${esc(r.raw_dir)}</code></div>
            <div><strong>Wyjście:</strong> <code>${esc(r.curated_dir)}</code></div>
          </div>
          ${pbipHtml}
          <div class="btn-row">
            ${r.has_pipeline ? `<button type="button" class="btn btn-primary btn-sm" data-run-report="${esc(r.name)}">▶ Uruchom pipeline</button>` : ''}
            <button type="button" class="btn btn-sm" data-upload-for="${esc(r.name)}">⬆ Wrzuć plik</button>
            ${r.pbip ? `<button type="button" class="btn btn-sm" data-pbip-diff="${esc(r.name)}">🔍 Audyt zmian .pbip</button>` : ''}
            <button type="button" class="btn btn-sm" data-e2e-checklist="${esc(r.name)}">📋 Checklista</button>
          </div>
        </article>
      `;
    }).join('') || '<p class="hint">Brak raportów w <code>app/reports/</code> — utwórz pierwszy w zakładce „Nowy raport”.</p>';

    const grid = document.getElementById('reportsGrid');
    grid.innerHTML = reportsHtml;

    grid.querySelectorAll('[data-run-report]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const name = btn.dataset.runReport;
        setBusy(btn, true, 'Uruchamiam...');
        try {
          const out = await api('/api/run', { method: 'POST', json: { target: name, skip_missing: false } });
          showLastRun(`Wynik pipeline: ${name}`, out.results.map(renderPipelineResult).join(''));
          toast(`Pipeline '${name}': ${out.status}`, out.status === 'ok' ? 'ok' : 'err');
          await refreshAll();
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    grid.querySelectorAll('[data-e2e-checklist]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const report = btn.dataset.e2eChecklist;
        setBusy(btn, true, 'Generuję...');
        try {
          const chk = await api(`/api/e2e/checklist?report=${encodeURIComponent(report)}`);
          const pagesHtml = (chk.pages || []).length
            ? `<div class="meta-bar">${chk.pages.map((p) => `<span class="badge ${p.changed_since_head ? 'badge-amber' : 'badge-slate'}">${esc(p.name)} (${p.visuals_count} wiz.)${p.changed_since_head ? ' · zmieniona' : ''}</span>`).join('')}</div>`
            : '<p class="hint">Brak zdefiniowanych stron PBIR.</p>';
          const stepsHtml = `<ol style="margin:0.5rem 0 0 1.2rem;line-height:1.6">${(chk.steps || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol>`;
          showLastRun(
            `Ręczna checklista wizualna: ${report}`,
            `${pagesHtml}${stepsHtml}<p class="hint" style="margin-block-start:0.65rem">Opcjonalne testy automatyczne na Windows: <code>pbi e2e probe</code> · <code>pbi e2e dax ${esc(report)}</code> · <code>pbi e2e ui ${esc(report)}</code></p>`,
          );
          toast(`Wygenerowano checklistę dla '${report}'`);
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    grid.querySelectorAll('[data-upload-for]').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.getElementById('uploadTarget').value = 'raw';
        document.getElementById('uploadSubdir').value = btn.dataset.uploadFor;
        document.getElementById('uploadCustomSubdir').value = '';
        switchTab('files');
      });
    });

    grid.querySelectorAll('[data-pbip-diff]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const report = btn.dataset.pbipDiff;
        setBusy(btn, true, 'Audytuję...');
        try {
          const audit = await api(`/api/pbip/diff?report=${encodeURIComponent(report)}&ref=HEAD`);
          const stCls = audit.status === 'ok' ? 'badge-teal' : (audit.status === 'warn' ? 'badge-amber' : 'badge-crimson');
          const rows = [
            ['Tabele', 'tables'], ['Kolumny', 'columns'], ['Miary DAX', 'measures'],
            ['Relacje', 'relationships'], ['Parametry', 'parameters'],
            ['Strony', 'pages'], ['Wizualizacje', 'visuals'],
          ].map(([label, key]) => {
            const c = audit.changes[key];
            if (!c.added.length && !c.modified.length && !c.removed.length) return '';
            return `<tr><td><strong>${label}</strong></td><td>${esc(c.added.join(', ') || '-')}</td><td>${esc(c.modified.join(', ') || '-')}</td><td>${esc(c.removed.join(', ') || '-')}</td></tr>`;
          }).filter(Boolean).join('');
          const diffTable = rows
            ? `<div class="table-wrap"><table><thead><tr><th>Element</th><th>Dodane (+)</th><th>Zmienione (~)</th><th>Usunięte (-)</th></tr></thead><tbody>${rows}</tbody></table></div>`
            : '<p class="hint">Brak niezatwierdzonych zmian semantycznych względem HEAD.</p>';
          const regsHtml = (audit.regressions || []).length
            ? audit.regressions.map((r) => `<div class="notice ${r.severity === 'error' ? 'err' : 'warn'}"><strong>[${esc(r.code)}]</strong> ${esc(r.message)}</div>`).join('')
            : '<div class="notice">Brak wykrytych regresji (TAB/JSON, lineageTag, wiązania wizuali, duplikaty DAX).</div>';
          showLastRun(
            `Audyt .pbip: ${report} (vs ${audit.ref})`,
            `<div class="meta-bar"><span class="badge ${stCls}">${esc(audit.status.toUpperCase())}</span><span>${esc(audit.summary)}</span></div>${diffTable}${regsHtml}`,
          );
          toast(`Audyt .pbip '${report}': ${audit.status}`, audit.status === 'error' ? 'err' : 'ok');
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    grid.querySelectorAll('[data-e2e-checklist]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const report = btn.dataset.e2eChecklist;
        setBusy(btn, true, 'Generuję...');
        try {
          const chk = await api(`/api/e2e/checklist?report=${encodeURIComponent(report)}`);
          const pagesHtml = (chk.pages || []).length
            ? `<div class="meta-bar">${chk.pages.map((p) => `<span class="badge ${p.changed_since_head ? 'badge-amber' : 'badge-slate'}">${esc(p.name)} (${p.visuals_count} wiz.)${p.changed_since_head ? ' · zmieniona' : ''}</span>`).join('')}</div>`
            : '<p class="hint">Brak zdefiniowanych stron PBIR.</p>';
          const stepsHtml = `<ol style="margin:0.5rem 0 0 1.2rem;line-height:1.6">${(chk.steps || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol>`;
          showLastRun(
            `Ręczna checklista wizualna: ${report}`,
            `${pagesHtml}${stepsHtml}<p class="hint" style="margin-block-start:0.65rem">Opcjonalne testy automatyczne na Windows: <code>pbi e2e probe</code> · <code>pbi e2e dax ${esc(report)}</code> · <code>pbi e2e ui ${esc(report)}</code></p>`,
          );
          toast(`Wygenerowano checklistę dla '${report}'`);
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    grid.querySelectorAll('[data-save-pbip-param]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const report = btn.dataset.savePbipParam;
        const val = grid.querySelector(`[data-pbip-param="${CSS.escape(report)}"]`)?.value || '';
        setBusy(btn, true, 'Zapis...');
        try {
          const res = await api('/api/pbip/param', {
            method: 'POST',
            json: { report, param_name: 'pDataRoot', value: val },
          });
          toast(`Zaktualizowano pDataRoot dla '${report}' (${res.valid ? 'OK' : 'uwagi'})`, res.valid ? 'ok' : 'err');
          await loadOverview();
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    grid.querySelectorAll('[data-e2e-checklist]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const report = btn.dataset.e2eChecklist;
        setBusy(btn, true, 'Generuję...');
        try {
          const chk = await api(`/api/e2e/checklist?report=${encodeURIComponent(report)}`);
          const pagesHtml = (chk.pages || []).length
            ? `<div class="meta-bar">${chk.pages.map((p) => `<span class="badge ${p.changed_since_head ? 'badge-amber' : 'badge-slate'}">${esc(p.name)} (${p.visuals_count} wiz.)${p.changed_since_head ? ' · zmieniona' : ''}</span>`).join('')}</div>`
            : '<p class="hint">Brak zdefiniowanych stron PBIR.</p>';
          const stepsHtml = `<ol style="margin:0.5rem 0 0 1.2rem;line-height:1.6">${(chk.steps || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol>`;
          showLastRun(
            `Ręczna checklista wizualna: ${report}`,
            `${pagesHtml}${stepsHtml}<p class="hint" style="margin-block-start:0.65rem">Opcjonalne testy automatyczne na Windows: <code>pbi e2e probe</code> · <code>pbi e2e dax ${esc(report)}</code> · <code>pbi e2e ui ${esc(report)}</code></p>`,
          );
          toast(`Wygenerowano checklistę dla '${report}'`);
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(btn, false);
        }
      });
    });

    // Shared pipelines & recipes
    const sharedHtml = [
      ...data.pipelines.map((p) => `
        <div class="list-row">
          <div><strong>${esc(p.name)}</strong> <span class="badge badge-teal">pipeline</span><div class="hint" style="margin:0">${esc(p.description || p.path)}</div></div>
          <button type="button" class="btn btn-sm" data-quick-run="${esc(p.name)}">▶ Uruchom</button>
        </div>
      `),
      ...data.recipes.map((r) => `
        <div class="list-row">
          <div><strong>${esc(r.name)}</strong> <span class="badge badge-amber">przepis</span><div class="hint" style="margin:0">${esc(r.description || r.path)}</div></div>
          <button type="button" class="btn btn-sm" data-pick-recipe="${esc(r.name)}">Użyj →</button>
        </div>
      `),
    ].join('');
    const sharedEl = document.getElementById('sharedPipelinesList');
    sharedEl.innerHTML = sharedHtml;
    sharedEl.querySelectorAll('[data-quick-run]').forEach((b) => {
      b.addEventListener('click', async () => {
        setBusy(b, true, '...');
        try {
          const out = await api('/api/run', { method: 'POST', json: { target: b.dataset.quickRun, skip_missing: true } });
          showLastRun(`Pipeline: ${b.dataset.quickRun}`, out.results.map(renderPipelineResult).join(''));
          toast(`Pipeline '${b.dataset.quickRun}': ${out.status}`, out.status === 'ok' ? 'ok' : 'err');
          await refreshAll();
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          setBusy(b, false);
        }
      });
    });
    sharedEl.querySelectorAll('[data-pick-recipe]').forEach((b) => {
      b.addEventListener('click', () => {
        document.getElementById('transformRecipe').value = b.dataset.pickRecipe;
        switchTab('files');
      });
    });

    // Profiles & logs
    document.getElementById('profilesList').innerHTML = data.profiles.length
      ? data.profiles.map((pf) => `
          <div class="list-row">
            <div><strong>${esc(pf.name)}</strong> <span class="hint">${pf.size_kb} KB</span></div>
            <a class="btn btn-sm btn-primary" href="${esc(pf.url)}" target="_blank" rel="noopener">Otwórz raport HTML ↗</a>
          </div>
        `).join('')
      : '<p class="hint">Brak wygenerowanych raportów profilowania. Wygeneruj dowolny w zakładce „Pliki & Transformacje” lub kliknij „Demo daily-bi”.</p>';

    document.getElementById('recentLogsList').innerHTML = data.recent_logs.length
      ? data.recent_logs.map((l) => `
          <div class="list-row">
            <div><code>${esc(l.flow)}</code> <span class="hint">${esc(l.started_at_utc)}</span></div>
            <span class="badge ${l.status === 'ok' ? 'badge-teal' : 'badge-crimson'}">${esc(l.status)} (${l.steps_count} kroków)</span>
          </div>
        `).join('')
      : '<p class="hint">Brak zapisanych przebiegów flow.</p>';

    // Populate recipe select
    const recSel = document.getElementById('transformRecipe');
    const prevRec = recSel.value;
    recSel.innerHTML = data.recipes.map((r) => `<option value="${esc(r.name)}">${esc(r.name)} — ${esc(r.description)}</option>`).join('');
    if (prevRec) recSel.value = prevRec;

    // Settings form + Auth box
    populateSettingsForm(data.env);
    renderAuthBox(data.auth);
  }

  // ---------- Files & Uploads ----------
  async function loadFiles() {
    const data = await api('/api/files');
    state.files = data;

    const subdirOpts = data.raw_subdirs.map((d) => `<option value="${esc(d)}">data/01_raw/${esc(d)}/</option>`).join('');
    ['uploadSubdir', 'spCopyDest'].forEach((id) => {
      const el = document.getElementById(id);
      const prev = el.value;
      el.innerHTML = subdirOpts;
      if (prev && data.raw_subdirs.includes(prev)) el.value = prev;
    });

    // Populate file selectors for transform / join / sqlite import
    const allDataFiles = [
      ...data.layers.raw,
      ...data.layers.samples,
      ...data.layers.mappings,
      ...data.layers.curated,
      ...data.layers.staging.filter((f) => f.ext !== '.html'),
    ];
    const fileOpts = allDataFiles.length
      ? allDataFiles.map((f) => `<option value="${esc(f.rel_path)}">${esc(f.rel_path)} (${f.size_kb} KB)</option>`).join('')
      : '<option value="">(brak plików w data/)</option>';

    ['transformInput', 'joinLeft', 'joinRight', 'sqliteImportSource'].forEach((id) => {
      const sel = document.getElementById(id);
      const prev = sel.value;
      sel.innerHTML = fileOpts;
      if (prev && allDataFiles.some((f) => f.rel_path === prev)) sel.value = prev;
    });

    renderFilesTable();
  }

  function renderFilesTable() {
    const items = state.files?.layers?.[state.activeLayer] || [];
    const wrap = document.getElementById('filesTableWrap');
    if (!items.length) {
      wrap.innerHTML = `<p class="hint" style="padding:0.85rem">Brak plików w warstwie <code>${esc(state.activeLayer)}</code>.</p>`;
      return;
    }
    const rows = items.map((f) => `
      <tr>
        <td><code>${esc(f.rel_path)}</code></td>
        <td>${f.size_kb} KB</td>
        <td>${esc(f.modified)}</td>
        <td>
          <div class="btn-row">
            ${f.ext !== '.html' ? `<button type="button" class="btn btn-sm" data-inspect-file="${esc(f.rel_path)}">Podgląd</button>` : `<a class="btn btn-sm btn-primary" href="/files/profile/${encodeURIComponent(f.name)}" target="_blank" rel="noopener">Otwórz HTML ↗</a>`}
            ${f.ext !== '.html' && f.ext !== '.sqlite' ? `<button type="button" class="btn btn-sm" data-use-transform="${esc(f.rel_path)}">Transformuj</button>` : ''}
            ${f.downloadable ? `<a class="btn btn-sm" href="/api/download?path=${encodeURIComponent(f.rel_path)}">Pobierz</a>` : ''}
            ${state.activeLayer === 'raw' ? `<button type="button" class="btn btn-sm btn-danger" data-delete-raw="${esc(f.rel_path)}">Usuń</button>` : ''}
          </div>
        </td>
      </tr>
    `).join('');
    wrap.innerHTML = `<table><thead><tr><th>Ścieżka</th><th>Rozmiar</th><th>Zmodyfikowano</th><th>Akcje</th></tr></thead><tbody>${rows}</tbody></table>`;

    wrap.querySelectorAll('[data-inspect-file]').forEach((b) => {
      b.addEventListener('click', () => inspectAndShow(b.dataset.inspectFile));
    });
    wrap.querySelectorAll('[data-use-transform]').forEach((b) => {
      b.addEventListener('click', () => {
        document.getElementById('transformInput').value = b.dataset.useTransform;
        document.getElementById('transformInput').scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    });
    wrap.querySelectorAll('[data-delete-raw]').forEach((b) => {
      b.addEventListener('click', async () => {
        const rel = b.dataset.deleteRaw;
        if (!confirm(`Usunąć plik ${rel} z data/01_raw/?`)) return;
        try {
          await api(`/api/files/raw?path=${encodeURIComponent(rel)}`, { method: 'DELETE' });
          toast(`Usunięto ${rel}`);
          await refreshAll();
        } catch (err) {
          toast(err.message, 'err');
        }
      });
    });
  }

  document.querySelectorAll('#fileLayerFilters .pill').forEach((pill) => {
    pill.addEventListener('click', () => {
      document.querySelectorAll('#fileLayerFilters .pill').forEach((p) => p.classList.remove('active'));
      pill.classList.add('active');
      state.activeLayer = pill.dataset.layer;
      renderFilesTable();
    });
  });

  async function inspectAndShow(relPath) {
    try {
      const info = await api(`/api/inspect?path=${encodeURIComponent(relPath)}`);
      state.inspectedPath = relPath;
      const card = document.getElementById('inspectorCard');
      document.getElementById('inspectorTitle').innerHTML = `Podgląd: <code>${esc(relPath)}</code>`;
      const meta = [];
      meta.push(`<span class="badge badge-slate">Typ: ${esc(info.kind)}</span>`);
      if (info.excel?.sheets?.length) {
        meta.push(`<span class="badge badge-amber">Arkusze: ${esc(info.excel.sheets.join(', '))}</span>`);
      }
      if (info.excel?.tables?.length) {
        meta.push(`<span class="badge badge-teal">Tabele Excela: ${esc(info.excel.tables.map((t) => t.name).join(', '))}</span>`);
      }
      if (info.tables?.length) {
        meta.push(`<span class="badge badge-teal">Tabele SQLite: ${esc(info.tables.map((t) => `${t.name}(${t.rows})`).join(', '))}</span>`);
      }
      document.getElementById('inspectorMeta').innerHTML = meta.join('');
      document.getElementById('inspectorBody').innerHTML = renderPreviewTable(info.preview);
      card.hidden = false;
      card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (err) {
      toast(`Błąd podglądu: ${err.message}`, 'err');
    }
  }

  document.getElementById('btnCloseInspector').addEventListener('click', () => {
    document.getElementById('inspectorCard').hidden = true;
  });
  document.getElementById('btnCloseLastRun').addEventListener('click', () => {
    document.getElementById('lastRunCard').hidden = true;
  });

  document.getElementById('btnProfileInspected').addEventListener('click', async (e) => {
    if (!state.inspectedPath) return;
    setBusy(e.target, true, 'Generuję...');
    try {
      const res = await api('/api/profile', { method: 'POST', json: { path: state.inspectedPath } });
      toast(`Wygenerowano ${res.name}`);
      window.open(res.url, '_blank', 'noopener');
      await loadOverview();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });

  // Upload Drag & Drop
  const uploadTargetSel = document.getElementById('uploadTarget');
  function syncUploadTargetUi() {
    const isRaw = uploadTargetSel.value === 'raw';
    document.getElementById('uploadSubdirWrap').hidden = !isRaw;
    document.getElementById('uploadCustomSubdirWrap').hidden = !isRaw;
  }
  uploadTargetSel.addEventListener('change', syncUploadTargetUi);
  syncUploadTargetUi();

  const dropzone = document.getElementById('dropzone');
  const fileInput = document.getElementById('fileInput');

  async function handleFilesUpload(fileList) {
    if (!fileList || !fileList.length) return;
    const target = uploadTargetSel.value;
    const customSub = document.getElementById('uploadCustomSubdir').value.trim();
    const subdir = target === 'raw' ? (customSub || document.getElementById('uploadSubdir').value) : '';
    const feedback = document.getElementById('uploadFeedback');
    const results = [];

    for (const file of Array.from(fileList)) {
      try {
        const qs = new URLSearchParams({ target, subdir, filename: file.name });
        const res = await api(`/api/upload?${qs.toString()}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: file,
        });
        results.push(`<div class="notice">Zapisano <code>${esc(res.saved_path)}</code> (${res.size_kb} KB)</div>`);
        toast(`Wrzucono ${file.name} → ${res.saved_path}`);
        if (res.inspection) {
          state.inspectedPath = res.saved_path;
          document.getElementById('inspectorTitle').innerHTML = `Podgląd wrzuconego pliku: <code>${esc(res.saved_path)}</code>`;
          document.getElementById('inspectorMeta').innerHTML = `<span class="badge badge-teal">Automatyczny inspect</span>`;
          document.getElementById('inspectorBody').innerHTML = renderPreviewTable(res.inspection.preview);
          document.getElementById('inspectorCard').hidden = false;
        }
      } catch (err) {
        results.push(`<div class="notice err">Błąd (${esc(file.name)}): ${esc(err.message)}</div>`);
        toast(err.message, 'err');
      }
    }
    feedback.innerHTML = results.join('');
    fileInput.value = '';
    await refreshAll();
  }

  dropzone.addEventListener('click', () => fileInput.click());
  dropzone.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      fileInput.click();
    }
  });
  dropzone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropzone.classList.add('dragover');
  });
  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
  dropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    handleFilesUpload(e.dataTransfer?.files);
  });
  fileInput.addEventListener('change', () => handleFilesUpload(fileInput.files));

  // Transform Form
  document.getElementById('transformForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    setBusy(btn, true, 'Przetwarzam...');
    try {
      const res = await api('/api/transform', {
        method: 'POST',
        json: {
          input_path: document.getElementById('transformInput').value,
          recipe: document.getElementById('transformRecipe').value,
          output_path: document.getElementById('transformOutput').value.trim() || null,
          dry_run: document.getElementById('transformDryRun').checked,
        },
      });
      document.getElementById('transformResult').innerHTML = `<div style="margin-block-start:0.85rem">${renderPipelineResult(res)}</div>`;
      toast(`Transformacja zakończona: ${res.status}`, res.status === 'failed' ? 'err' : 'ok');
      await refreshAll();
    } catch (err) {
      document.getElementById('transformResult').innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  // ---------- Join & SQLite ----------
  async function loadJoinColsHint(selectId, hintId, keyInputId) {
    const path = document.getElementById(selectId).value;
    if (!path) return;
    try {
      const info = await api(`/api/inspect?path=${encodeURIComponent(path)}`);
      const cols = info.preview?.columns || [];
      const wrap = document.getElementById(hintId);
      wrap.innerHTML = cols.map((c) => `<span class="col-chip" data-col="${esc(c.name)}" title="Kliknij, aby wstawić jako klucz">${esc(c.name)}</span>`).join('');
      wrap.querySelectorAll('.col-chip').forEach((ch) => {
        ch.addEventListener('click', () => {
          document.getElementById(keyInputId).value = ch.dataset.col;
        });
      });
    } catch (err) {
      toast(err.message, 'err');
    }
  }
  document.getElementById('btnInspectLeft').addEventListener('click', () => loadJoinColsHint('joinLeft', 'joinLeftColsHint', 'joinLeftOn'));
  document.getElementById('btnInspectRight').addEventListener('click', () => loadJoinColsHint('joinRight', 'joinRightColsHint', 'joinRightOn'));

  document.getElementById('joinForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    setBusy(btn, true, 'Łączę...');
    try {
      const res = await api('/api/join', {
        method: 'POST',
        json: {
          left: document.getElementById('joinLeft').value,
          right: document.getElementById('joinRight').value,
          how: document.getElementById('joinHow').value,
          left_on: document.getElementById('joinLeftOn').value.trim(),
          right_on: document.getElementById('joinRightOn').value.trim(),
          left_cols: document.getElementById('joinLeftCols').value.trim(),
          right_cols: document.getElementById('joinRightCols').value.trim(),
          output: document.getElementById('joinOutput').value.trim(),
          as_strings: document.getElementById('joinAsStrings').checked,
          normalize_keys: document.getElementById('joinNormKeys').checked,
          strip_accents: document.getElementById('joinStripAccents').checked,
        },
      });
      const dl = res.saved_output
        ? `<div class="notice">Zapisano wynik: <code>${esc(res.saved_output)}</code> <a class="btn btn-sm" href="/api/download?path=${encodeURIComponent(res.saved_output)}">Pobierz</a></div>`
        : '';
      document.getElementById('joinResult').innerHTML = `
        <div class="notice warn">${esc(res.diagnostic)}</div>
        ${dl}
        <div style="margin-block-start:0.75rem">${renderPreviewTable(res.preview)}</div>
      `;
      toast(`Join gotowy (${res.rows_out} wierszy)`);
      if (res.saved_output) await loadFiles();
    } catch (err) {
      document.getElementById('joinResult').innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  async function loadSqlite() {
    const data = await api('/api/sqlite');
    state.sqlite = data;
    document.getElementById('sqliteBadge').textContent = data.exists ? `${data.tables.length} tabel · ${data.size_kb} KB` : 'Nie utworzono';
    const wrap = document.getElementById('sqliteTablesWrap');
    if (!data.exists || !data.tables.length) {
      wrap.innerHTML = '<p class="hint" style="padding:0.75rem">Baza SQLite jest pusta — zaimportuj plik poniżej lub uruchom „Demo daily-bi”.</p>';
      return;
    }
    const rows = data.tables.map((t) => `
      <tr>
        <td><button type="button" class="btn btn-sm" data-sql-tbl="${esc(t.name)}">${esc(t.name)}</button></td>
        <td>${esc(t.type)}</td>
        <td>${t.rows}</td>
        <td><code>${esc(t.columns.slice(0, 5).join(', '))}${t.columns.length > 5 ? '…' : ''}</code></td>
      </tr>
    `).join('');
    wrap.innerHTML = `<table><thead><tr><th>Tabela</th><th>Typ</th><th>Wiersze</th><th>Kolumny</th></tr></thead><tbody>${rows}</tbody></table>`;
    wrap.querySelectorAll('[data-sql-tbl]').forEach((b) => {
      b.addEventListener('click', () => {
        document.getElementById('sqliteSql').value = `SELECT * FROM "${b.dataset.sqlTbl}" LIMIT 50;`;
        document.getElementById('sqliteQueryForm').requestSubmit();
      });
    });
  }

  document.getElementById('sqliteImportForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    setBusy(btn, true, 'Importuję...');
    try {
      const res = await api('/api/sqlite/import', {
        method: 'POST',
        json: {
          source_path: document.getElementById('sqliteImportSource').value,
          table_name: document.getElementById('sqliteImportTable').value.trim() || null,
          if_exists: document.getElementById('sqliteImportMode').value,
          separator: document.getElementById('sqliteImportSep').value || ';',
        },
      });
      toast(`Zaimportowano ${res.rows} wierszy do tabeli '${res.table}'`);
      await loadSqlite();
      await loadOverview();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  document.getElementById('sqliteQueryForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    setBusy(btn, true, 'Wykonuję...');
    try {
      const res = await api('/api/sqlite/query', {
        method: 'POST',
        json: { sql: document.getElementById('sqliteSql').value },
      });
      document.getElementById('sqliteQueryResult').innerHTML = `<div style="margin-block-start:0.75rem">${renderPreviewTable(res)}</div>`;
    } catch (err) {
      document.getElementById('sqliteQueryResult').innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  async function doSqliteExport(mode, btn) {
    setBusy(btn, true, 'Eksportuję...');
    try {
      const res = await api('/api/sqlite/export', { method: 'POST', json: { mode, format: 'both' } });
      const links = res.files.map((f) => `<div><code>${esc(f)}</code> <a class="btn btn-sm" href="/api/download?path=${encodeURIComponent(f)}">Pobierz</a></div>`).join('');
      document.getElementById('sqliteExportResult').innerHTML = `<div class="notice">Wyeksportowano ${res.tables_count} tabel:${links}</div>`;
      toast(`Wyeksportowano ${res.files.length} plików dla Power BI`);
      await loadFiles();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  }
  document.getElementById('btnExportSingleXlsx').addEventListener('click', (e) => doSqliteExport('single_workbook', e.target));
  document.getElementById('btnExportBoth').addEventListener('click', (e) => doSqliteExport('separate', e.target));

  // ---------- Init New Report / Recipe ----------
  const initKind = document.getElementById('initKind');
  function syncInitUi() {
    const isRep = initKind.value === 'report';
    document.getElementById('initSourceWrap').hidden = !isRep;
    document.getElementById('initPbipWrap').hidden = !isRep;
    document.getElementById('initReqWrap').hidden = !isRep;
    document.getElementById('initPrdFileWrap').hidden = !isRep;
  }
  initKind.addEventListener('change', syncInitUi);
  syncInitUi();

  async function uploadPrdIfSelected(reportName, fileInputEl) {
    const f = fileInputEl?.files?.[0];
    if (!f) return null;
    const qs = new URLSearchParams({ name: reportName, filename: f.name });
    return api(`/api/report-doc?${qs.toString()}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: f,
    });
  }

  document.getElementById('initForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    const prdInput = document.getElementById('initPrdFile');
    setBusy(btn, true, 'Tworzę...');
    try {
      const res = await api('/api/init', {
        method: 'POST',
        json: {
          name: document.getElementById('initName').value.trim(),
          kind: initKind.value,
          source_type: document.getElementById('initSource').value,
          with_pbip: document.getElementById('initWithPbip').checked,
          requirements_text: document.getElementById('initRequirements').value.trim() || null,
        },
      });
      let docRes = null;
      if (res.kind === 'report') {
        docRes = await uploadPrdIfSelected(res.name, prdInput);
      }
      const details = res.kind === 'report'
        ? `Utworzono raport <strong>${esc(res.name)}</strong>:<br>• Folder raportu: <code>${esc(res.report_dir)}</code><br>• Folder na surowe pliki: <code>${esc(res.raw_dir)}</code><br>• PRD i historia sesji: <code>${esc(res.prd_file)}</code> · <code>${esc(res.changelog_file)}</code>${docRes ? `<br>• Załączono wymagania: <code>${esc(docRes.saved_path)}</code>` : ''}${res.pbip_file ? `<br>• Projekt .pbip: <code>${esc(res.pbip_file)}</code>` : ''}<br><br>W GitHub Copilot wpisz: <code>/new-report ${esc(res.name)}</code> (lub później <code>/continue-report ${esc(res.name)}</code>)`
        : `Utworzono przepis: <code>${esc(res.created_path)}</code>`;
      document.getElementById('initResult').innerHTML = `<div class="notice">${details}</div>`;
      toast(`Utworzono ${res.name}`);
      document.getElementById('initName').value = '';
      document.getElementById('initRequirements').value = '';
      if (prdInput) prdInput.value = '';
      await refreshAll();
    } catch (err) {
      document.getElementById('initResult').innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  document.getElementById('adoptForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    const name = document.getElementById('adoptName').value.trim();
    const srcPath = document.getElementById('adoptSourcePath').value.trim();
    const pbixInput = document.getElementById('adoptPbixFile');
    const pbixFile = pbixInput.files?.[0];
    const adoptReq = document.getElementById('adoptRequirements').value.trim() || null;
    const adoptPrdInput = document.getElementById('adoptPrdFile');
    if (!srcPath && !pbixFile) {
      toast('Podaj ścieżkę do .pbip/.pbix albo wybierz plik .pbix', 'err');
      return;
    }
    setBusy(btn, true, 'Adoptuję...');
    try {
      let res;
      if (pbixFile && !srcPath) {
        const qs = new URLSearchParams({ name, filename: pbixFile.name, source_type: 'local_file' });
        if (adoptReq) qs.set('requirements', adoptReq);
        res = await api(`/api/adopt-pbix?${qs.toString()}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: pbixFile,
        });
      } else {
        res = await api('/api/init', {
          method: 'POST',
          json: {
            name,
            kind: 'report',
            source_type: 'local_file',
            from_existing: srcPath,
            requirements_text: adoptReq,
          },
        });
      }
      const docRes = await uploadPrdIfSelected(res.name, adoptPrdInput);
      const warns = (res.validation_warnings || []).map((w) => `<div class="notice warn">${esc(w)}</div>`).join('');
      const errs = (res.validation_errors || []).map((er) => `<div class="notice err">${esc(er)}</div>`).join('');
      const prdLine = `<br>• PRD i historia sesji: <code>app/reports/${esc(res.name)}/PRD.md</code> · <code>CHANGELOG.md</code>${docRes ? `<br>• Załączono wymagania: <code>${esc(docRes.saved_path)}</code>` : ''}`;
      const summary = res.mode === 'pbix'
        ? `Zaadoptowano <strong>.pbix</strong> jako <code>${esc(res.name)}</code>:<br>• Kopia bazowa: <code>${esc(res.pbix_file)}</code>${prdLine}<br>• Strony: ${(res.pbix_meta?.pages || []).length}, wizualizacje: ${res.pbix_meta?.total_visuals ?? 0}<br><br>Następny krok: otwórz plik w Power BI Desktop → <strong>File → Save As → .pbip</strong> (TMDL + PBIR) do <code>app/reports/${esc(res.name)}/pbip/</code>, a potem zrób commit bazowy!`
        : `Zaadoptowano <strong>.pbip</strong> jako <code>${esc(res.name)}</code>:<br>• Projekt: <code>${esc(res.pbip_file)}</code>${prdLine}<br>• TMDL: ${res.tmdl_ready ? 'OK' : 'wymaga konwersji'} · PBIR: ${res.pbir_ready ? 'OK' : 'wymaga konwersji'}<br><br><strong>Ważne:</strong> Zrób lokalny commit bazowy PRZED zmianami agenta, a potem użyj <code>/continue-report ${esc(res.name)}</code>!`;
      document.getElementById('adoptResult').innerHTML = `<div class="notice">${summary}</div>${warns}${errs}`;
      toast(`Zaadoptowano raport '${res.name}' (${res.mode})`);
      document.getElementById('adoptName').value = '';
      document.getElementById('adoptSourcePath').value = '';
      document.getElementById('adoptRequirements').value = '';
      pbixInput.value = '';
      if (adoptPrdInput) adoptPrdInput.value = '';
      await refreshAll();
    } catch (err) {
      document.getElementById('adoptResult').innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  // ---------- Settings, SharePoint & Auth ----------
  function populateSettingsForm(envData) {
    const form = document.getElementById('settingsForm');
    Object.entries(envData.values || {}).forEach(([k, v]) => {
      const field = form.elements.namedItem(k);
      if (field) field.value = v ?? '';
    });
    const sp = envData.sharepoint_sync_status;
    const box = document.getElementById('spSyncStatusBox');
    if (!sp.configured) {
      box.innerHTML = '<div class="notice warn">Nie ustawiono jeszcze <code>SHAREPOINT_SYNC_DIR</code>. Wklej lokalną ścieżkę folderu zsynchronizowanego przez OneDrive.</div>';
    } else if (sp.exists) {
      box.innerHTML = `<div class="notice">Folder SharePoint dostępny lokalnie (<code>${esc(sp.path)}</code> · ${sp.entries_count} elementów).</div>`;
    } else {
      box.innerHTML = `<div class="notice err">Folder nie istnieje na tym komputerze: <code>${esc(sp.path)}</code></div>`;
    }
  }

  function renderAuthBox(auth) {
    document.getElementById('authBadge').textContent = auth.cached ? 'Token w cache' : 'Niezalogowany';
    document.getElementById('authBadge').className = `badge ${auth.cached ? 'badge-teal' : 'badge-amber'}`;
    document.getElementById('authDetails').innerHTML = `
      <div><strong>Magazyn tokenu:</strong> ${esc(auth.backend)}</div>
      <div><strong>Plik cache (poza Git):</strong> <code>${esc(auth.cache_path)}</code></div>
      <div><strong>Biblioteka MSAL:</strong> ${auth.msal_installed ? 'Zainstalowana' : 'Brak (zainstaluj <code>pip install -e ".[sharepoint]"</code>)'}</div>
      <div><strong>Zalogowane konta:</strong> ${auth.accounts.length ? esc(auth.accounts.join(', ')) : 'brak'}</div>
    `;
  }

  document.getElementById('settingsForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    setBusy(btn, true, 'Zapisuję...');
    try {
      const fd = new FormData(e.target);
      const payload = Object.fromEntries(fd.entries());
      const updated = await api('/api/settings', { method: 'POST', json: payload });
      populateSettingsForm(updated);
      toast('Zapisano ustawienia w .env');
      await loadOverview();
      await loadSharePointLocal();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  });

  document.getElementById('btnAuthLogin').addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Otwieram logowanie...');
    try {
      const auth = await api('/api/auth/login', { method: 'POST', json: { method: 'interactive' } });
      renderAuthBox(auth);
      toast('Zalogowano pomyślnie i zapisano token w DPAPI');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });

  document.getElementById('btnAuthLogout').addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Usuwam...');
    try {
      const auth = await api('/api/auth/logout', { method: 'POST', json: {} });
      renderAuthBox(auth);
      toast('Usunięto zapisany token');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });

  async function loadSharePointLocal(subpath = state.spSubpath) {
    state.spSubpath = subpath;
    const wrap = document.getElementById('spBrowserWrap');
    const pathEl = document.getElementById('spCurrentPath');
    try {
      const data = await api(`/api/sharepoint/local?subpath=${encodeURIComponent(subpath)}`);
      if (!data.configured) {
        pathEl.textContent = 'Ustaw SHAREPOINT_SYNC_DIR po lewej i zapisz.';
        wrap.innerHTML = '<p class="hint" style="padding:0.75rem">Brak skonfigurowanej ścieżki lokalnej SharePoint.</p>';
        return;
      }
      if (!data.exists) {
        pathEl.innerHTML = `Ścieżka nie istnieje: <code>${esc(data.path)}</code>`;
        wrap.innerHTML = '<p class="hint" style="padding:0.75rem">Sprawdź poprawność ścieżki OneDrive.</p>';
        return;
      }
      pathEl.innerHTML = `Folder: <code>${esc(data.path)}</code>`;
      const parentRow = data.subpath
        ? `<tr><td colspan="3"><button type="button" class="btn btn-sm" id="btnSpUp">⬅ Poziom wyżej</button></td></tr>`
        : '';
      const rows = data.entries.map((it) => `
        <tr>
          <td>${it.is_dir ? `<button type="button" class="btn btn-sm" data-sp-dir="${esc(it.rel_path)}">📁 ${esc(it.name)}</button>` : `<code>${esc(it.name)}</code>`}</td>
          <td>${it.is_dir ? 'folder' : `${it.size_kb} KB`}</td>
          <td>${it.is_dir ? '' : `<button type="button" class="btn btn-sm btn-primary" data-sp-copy="${esc(it.rel_path)}">Kopiuj do 01_raw</button>`}</td>
        </tr>
      `).join('');
      wrap.innerHTML = `<table><thead><tr><th>Nazwa</th><th>Rozmiar</th><th>Akcja</th></tr></thead><tbody>${parentRow}${rows}</tbody></table>`;

      document.getElementById('btnSpUp')?.addEventListener('click', () => {
        const parts = data.subpath.split('/').filter(Boolean);
        parts.pop();
        loadSharePointLocal(parts.join('/'));
      });
      wrap.querySelectorAll('[data-sp-dir]').forEach((b) => {
        b.addEventListener('click', () => loadSharePointLocal(b.dataset.spDir));
      });
      wrap.querySelectorAll('[data-sp-copy]').forEach((b) => {
        b.addEventListener('click', async () => {
          const dest = document.getElementById('spCopyDest').value;
          setBusy(b, true, 'Kopiuję...');
          try {
            const res = await api('/api/sharepoint/copy', {
              method: 'POST',
              json: { sp_path: b.dataset.spCopy, dest_subdir: dest },
            });
            toast(`Skopiowano do ${res.copied_to}`);
            await loadFiles();
          } catch (err) {
            toast(err.message, 'err');
          } finally {
            setBusy(b, false);
          }
        });
      });
    } catch (err) {
      wrap.innerHTML = `<div class="notice err">${esc(err.message)}</div>`;
    }
  }
  document.getElementById('btnReloadSp').addEventListener('click', () => loadSharePointLocal(state.spSubpath));

  // ---------- Action Log & Tool Stats ----------
  async function loadActionLogsAndStats() {
    const days = document.getElementById('logStatsDays').value;
    const qsStats = days ? `?days=${encodeURIComponent(days)}` : '';
    const qsLogs = new URLSearchParams({
      limit: document.getElementById('logFilterLimit').value || '50',
      surface: document.getElementById('logFilterSurface').value,
      actor: document.getElementById('logFilterActor').value,
      status: document.getElementById('logFilterStatus').value,
      search: document.getElementById('logFilterSearch').value.trim(),
      days,
    });
    try {
      const [stats, logsData] = await Promise.all([
        api(`/api/logs/stats${qsStats}`),
        api(`/api/logs/actions?${qsLogs.toString()}`),
      ]);
      renderLogStats(stats);
      renderActionLogTable(logsData.events || []);
    } catch (err) {
      toast(`Błąd odczytu logów: ${err.message}`, 'err');
    }
  }

  function renderLogStats(stats) {
    const ledgerBadge = document.getElementById('logLedgerBadge');
    if (ledgerBadge) {
      const since = String(stats.tracking_since_utc || '').slice(0, 10);
      ledgerBadge.textContent = stats.since_days
        ? `Okno: ostatnie ${stats.since_days} dni`
        : (since ? `Stały rejestr od ${since}` : 'Stały rejestr (tool_stats.json)');
    }
    const cards = [
      { num: stats.total_calls, lbl: 'Łącznie wywołań narzędzi', cls: '' },
      { num: `${stats.success_rate_pct}%`, lbl: `Sukces (${stats.ok_calls} ok)`, cls: 'teal' },
      { num: stats.agent_calls, lbl: 'Wywołania agentów AI', cls: 'slate' },
      { num: stats.failed_calls, lbl: 'Błędy do analizy', cls: '' },
      { num: `${stats.unique_tools_used} / ${stats.total_catalog_tools}`, lbl: 'Użyte narzędzia z katalogu', cls: 'teal' },
    ];
    document.getElementById('logStatsCards').innerHTML = cards.map((c) => `
      <div class="stat-box ${c.cls}">
        <div class="stat-num">${esc(c.num)}</div>
        <div class="stat-lbl">${esc(c.lbl)}</div>
      </div>
    `).join('');

    const toolWrap = document.getElementById('toolStatsTableWrap');
    if (!stats.tools?.length) {
      toolWrap.innerHTML = '<p class="hint" style="padding:0.8rem">Brak jeszcze zarejestrowanych wywołań narzędzi.</p>';
    } else {
      const maxCalls = Math.max(...stats.tools.map((t) => t.calls), 1);
      const rows = stats.tools.map((t) => {
        const pct = Math.max(6, Math.round((t.calls / maxCalls) * 100));
        const lastTxt = t.days_since_last_used !== null && t.days_since_last_used !== undefined
          ? `${String(t.last_used_utc || '').slice(0, 10)} (${t.days_since_last_used}d)`
          : String(t.last_used_utc || '').slice(0, 10);
        return `
          <tr>
            <td><code>${esc(t.tool)}</code> <span class="hint">${esc(t.category)}</span></td>
            <td><span class="usage-bar-track"><span class="usage-bar-fill" style="inline-size:${pct}%"></span></span><strong>${t.calls}</strong></td>
            <td>${t.success_rate_pct}%</td>
            <td>${t.agent_calls}</td>
            <td>${t.avg_ms} ms</td>
            <td style="white-space:nowrap">${esc(lastTxt)}</td>
          </tr>
        `;
      }).join('');
      toolWrap.innerHTML = `<table><thead><tr><th>Narzędzie (Tool)</th><th>Wywołania</th><th>Sukces</th><th>Agenci</th><th>Śr. czas</th><th>Ostatnio</th></tr></thead><tbody>${rows}</tbody></table>`;
    }

    const actors = Object.entries(stats.by_actor_detail || {});
    const surfaces = Object.entries(stats.by_surface || {});
    document.getElementById('actorBreakdownBox').innerHTML = (actors.length || surfaces.length)
      ? `
        <div class="meta-bar">${actors.map(([k, v]) => `<span class="badge badge-slate">${esc(k)}: ${v}</span>`).join('')}</div>
        <div class="meta-bar" style="margin-block-end:0">${surfaces.map(([k, v]) => `<span class="badge badge-teal">${esc(k)}: ${v}</span>`).join('')}</div>
      `
      : '<p class="hint" style="margin:0">Brak danych o aktorach.</p>';

    const months = Object.entries(stats.by_month || {});
    const monthBox = document.getElementById('monthlyTrendBox');
    if (monthBox) {
      monthBox.innerHTML = months.length
        ? `<div class="meta-bar" style="margin-block-end:0">${months.map(([m, d]) => `<span class="badge badge-amber">${esc(m)}: ${d.calls} (AI: ${d.agent_calls || 0})</span>`).join('')}</div>`
        : '';
    }

    const unused = stats.unused_tools || [];
    const dormant = stats.dormant_tools || [];
    document.getElementById('unusedCountBadge').textContent = String(unused.length);
    const dormantHtml = dormant.length
      ? `<div style="width:100%;margin-block-end:0.45rem"><span class="badge badge-crimson">Dawno nieużywane (&gt;=30d): ${dormant.map((d) => `${esc(d.tool)} (${d.days_since_last_used}d)`).join(', ')}</span></div>`
      : '';
    document.getElementById('unusedToolsBox').innerHTML = dormantHtml + (unused.length
      ? unused.map((t) => `<span class="col-chip">${esc(t)}</span>`).join('')
      : '<span class="badge badge-teal">Wszystkie narzędzia w katalogu zostały użyte!</span>');

    const errs = stats.recent_errors || [];
    document.getElementById('errorsCountBadge').textContent = String(errs.length);
    document.getElementById('recentErrorsBox').innerHTML = errs.length
      ? errs.slice(0, 6).map((e) => `
          <div class="list-row">
            <div>
              <code>${esc(e.tool)}</code> <span class="hint">${esc(String(e.timestamp_utc || '').slice(0, 19).replace('T', ' '))} · ${esc(e.actor)}</span>
              <div style="color:var(--crimson);font-size:0.8rem">${esc(e.error || e.error_type || 'Błąd')}</div>
            </div>
          </div>
        `).join('')
      : '<p class="hint" style="margin:0">Brak błędów w wybranym okresie.</p>';
  }

  function renderActionLogTable(events) {
    const wrap = document.getElementById('actionLogTableWrap');
    if (!events.length) {
      wrap.innerHTML = '<p class="hint" style="padding:0.8rem">Brak wpisów pasujących do filtrów.</p>';
      return;
    }
    const rows = events.map((ev) => {
      const ts = String(ev.timestamp_utc || '').slice(0, 19).replace('T', ' ');
      const stCls = ev.status === 'ok' ? 'badge-teal' : (ev.status === 'interrupted' ? 'badge-amber' : 'badge-crimson');
      const actorCls = ev.actor === 'agent' ? 'badge-amber' : 'badge-slate';
      const detailObj = { args: ev.args || {}, outputs: ev.outputs || [], metrics: ev.metrics || {} };
      if (ev.error) detailObj.error = ev.error;
      return `
        <tr>
          <td style="white-space:nowrap"><code>${esc(ts)}</code></td>
          <td><code>${esc(ev.tool)}</code></td>
          <td><span class="badge ${actorCls}">${esc(ev.actor_detail || ev.actor)}</span></td>
          <td><span class="badge badge-slate">${esc(ev.surface)}</span></td>
          <td><span class="badge ${stCls}">${esc(ev.status)}</span></td>
          <td style="white-space:nowrap">${ev.duration_ms} ms</td>
          <td>
            ${ev.summary ? `<div>${esc(ev.summary)}</div>` : ''}
            ${ev.error ? `<div style="color:var(--crimson)">${esc(ev.error)}</div>` : ''}
            <details class="log-detail">
              <summary>Argumenty / metryki</summary>
              <pre>${esc(JSON.stringify(detailObj, null, 2))}</pre>
            </details>
          </td>
        </tr>
      `;
    }).join('');
    wrap.innerHTML = `<table><thead><tr><th>Czas (UTC)</th><th>Narzędzie</th><th>Aktor</th><th>Pow.</th><th>Status</th><th>Czas</th><th>Szczegóły</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  ['logStatsDays', 'logFilterSurface', 'logFilterActor', 'logFilterStatus', 'logFilterLimit'].forEach((id) => {
    document.getElementById(id).addEventListener('change', () => loadActionLogsAndStats());
  });
  let searchTimer = null;
  document.getElementById('logFilterSearch').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadActionLogsAndStats(), 220);
  });
  let lastReadiness = null;

  function renderReadinessHtml(res) {
    const rows = (res.checks || []).map((c) => {
      const badgeCls = c.status === 'ok' ? 'badge-teal' : (c.status === 'warn' ? 'badge-amber' : 'badge-slate');
      const actionCell = c.action
        ? `<div style="margin-top:0.2rem;font-size:0.8rem"><strong>Co zrobić:</strong> ${esc(c.action)}</div>`
        : '';
      return `
        <tr>
          <td style="white-space:nowrap">${c.step}/${c.total}</td>
          <td><strong>${esc(c.title)}</strong></td>
          <td><span class="badge ${badgeCls}">${esc(c.status.toUpperCase())}</span></td>
          <td>${esc(c.summary)}${actionCell}</td>
        </tr>
      `;
    }).join('');
    const note = res.warn_count > 0
      ? `<div class="notice warn">Wykryto <strong>${res.warn_count}</strong> zalecanych kroków (ostrzeżeń) — <strong>nie blokują one pracy</strong>, ale warto je wykonać dla pełnego komfortu w VS Code i Windows.</div>`
      : '<div class="notice">Wszystkie sprawdzone wymagania środowiska są spełnione!</div>';
    return `${note}<div class="table-wrap"><table><thead><tr><th>Krok</th><th>Wymaganie</th><th>Status</th><th>Wynik i rekomendacja</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  async function loadReadinessBanner() {
    try {
      const res = await api('/api/readiness?silent=1');
      lastReadiness = res;
      const banner = document.getElementById('readinessBanner');
      if (!banner) return;
      if (res.warn_count > 0) {
        const titles = (res.warnings || []).slice(0, 3).map((w) => w.title).join(', ');
        const extra = res.warn_count > 3 ? ` (+${res.warn_count - 3} więcej)` : '';
        document.getElementById('readinessBannerText').innerHTML =
          `<strong>Zalecane kroki konfiguracji (${res.warn_count} ostrzeżenia — nie blokują pracy):</strong> ${esc(titles)}${esc(extra)}`;
        banner.hidden = false;
        banner.style.display = 'flex';
      } else {
        banner.hidden = true;
        banner.style.display = 'none';
      }
    } catch {
      // Non-blocking background check
    }
  }

  document.getElementById('btnShowReadinessDetails')?.addEventListener('click', () => {
    if (!lastReadiness) return;
    showLastRun(
      `Wymagania środowiska (${lastReadiness.ok_count} OK · ${lastReadiness.warn_count} WARN · ${lastReadiness.info_count} INFO)`,
      renderReadinessHtml(lastReadiness),
    );
  });
  document.getElementById('btnDismissReadiness')?.addEventListener('click', () => {
    const banner = document.getElementById('readinessBanner');
    if (banner) {
      banner.hidden = true;
      banner.style.display = 'none';
    }
  });
  document.getElementById('btnReadinessCheck')?.addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Sprawdzam 13 kroków...');
    try {
      const res = await api('/api/readiness');
      lastReadiness = res;
      switchTab('dashboard');
      showLastRun(
        `Wymagania środowiska (${res.ok_count} OK · ${res.warn_count} WARN · ${res.info_count} INFO)`,
        renderReadinessHtml(res),
      );
      toast(
        res.warn_count > 0
          ? `Sprawdzono środowisko: ${res.ok_count} OK, ${res.warn_count} ostrzeżeń (nieblokujące)`
          : `Środowisko gotowe (${res.ok_count} OK)`,
        res.warn_count > 0 ? 'warn' : 'ok',
      );
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });

  document.getElementById('btnReloadLogs').addEventListener('click', () => loadActionLogsAndStats());
  let lastDiagnosticText = '';
  document.getElementById('btnDiagnosticDump').addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Generuję zrzut...');
    try {
      const res = await api('/api/logs/dump?format=markdown&limit=40');
      lastDiagnosticText = res.content || '';
      document.getElementById('diagnosticDumpTitle').textContent = 'Zrzut diagnostyczny (Markdown — gotowy do wklejenia w czacie)';
      document.getElementById('diagnosticDumpMeta').innerHTML = `Zapisano lokalnie w <code>${esc(res.saved_path)}</code> (folder <code>logs/</code> jest gitignored). Kliknij „Kopiuj do schowka” i wklej do czatu, gdy coś wymaga poprawki.`;
      document.getElementById('diagnosticDumpPre').textContent = lastDiagnosticText;
      document.getElementById('diagnosticDumpCard').hidden = false;
      toast('Wygenerowano zrzut diagnostyczny (bez sekretów)');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });
  document.getElementById('btnE2eProbe').addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Sprawdzam E2E...');
    try {
      const probe = await api('/api/e2e/probe');
      const lines = [
        `Platforma: ${probe.platform_detail}`,
        `PBIDesktop.exe: ${probe.pbi_desktop_exe || 'nie wykryto'}`,
        `AdomdClient.dll: ${probe.adomd_dll || 'nie wykryto'}`,
        `Aktywne porty msmdsrv: ${(probe.live_msmdsrv_ports || []).join(', ') || 'brak'}`,
        `WebView2 CDP (${probe.webview2_cdp?.port || 9222}): ${probe.webview2_cdp?.reachable ? 'OK' : 'niedostępny'}`,
        '',
        'Dostępne warstwy (100% opcjonalne):',
        ...Object.entries(probe.capabilities || {}).map(([k, v]) => `- ${k}: [${v.status}] ${v.reason}`),
        '',
        'Rekomendacje:',
        ...(probe.recommendations || []).map((r) => `- ${r}`),
      ];
      lastDiagnosticText = lines.join('\n');
      document.getElementById('diagnosticDumpTitle').textContent = 'Sonda opcjonalnego E2E (Power BI Desktop)';
      document.getElementById('diagnosticDumpMeta').textContent = 'Sprawdzenie tylko do odczytu — brak E2E nigdy nie blokuje pracy ani ręcznej kontroli wizualnej.';
      document.getElementById('diagnosticDumpPre').textContent = lastDiagnosticText;
      document.getElementById('diagnosticDumpCard').hidden = false;
      toast('Zakończono sondę E2E');
      await loadActionLogsAndStats();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });
  document.getElementById('btnCopyDump').addEventListener('click', async () => {
    if (!lastDiagnosticText) return;
    try {
      await navigator.clipboard.writeText(lastDiagnosticText);
      toast('Skopiowano zrzut do schowka — możesz wkleić go do czatu');
    } catch {
      toast('Zaznacz tekst w ramce poniżej i skopiuj ręcznie (Ctrl+C)', 'warn');
    }
  });
  document.getElementById('btnCloseDump').addEventListener('click', () => {
    document.getElementById('diagnosticDumpCard').hidden = true;
  });
  document.getElementById('btnClearLogs').addEventListener('click', async () => {
    if (!confirm('Wyczyścić szczegółowy dziennik actions.jsonl? (Stałe statystyki użycia w tool_stats.json zostaną zachowane.)')) return;
    try {
      await api('/api/logs/clear', { method: 'POST', json: { reset_stats: false } });
      toast('Wyczyszczono szczegółowy dziennik — stałe statystyki narzędzi zostały zachowane');
      await loadActionLogsAndStats();
    } catch (err) {
      toast(err.message, 'err');
    }
  });

  // ---------- Global Header Actions ----------
  document.getElementById('btnRunAllOffline').addEventListener('click', async (e) => {
    setBusy(e.target, true, 'Uruchamiam...');
    try {
      const out = await api('/api/run', { method: 'POST', json: { target: 'all', skip_missing: true } });
      switchTab('dashboard');
      showLastRun('Wynik: pbi run --all --skip-missing', out.results.map(renderPipelineResult).join(''));
      toast(`Uruchomiono wszystkie lokalne pipeline'y (${out.status})`, out.status === 'ok' ? 'ok' : 'err');
      await refreshAll();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(e.target, false);
    }
  });

  async function runNamedFlow(flowName, btn) {
    setBusy(btn, true, `Flow: ${flowName}...`);
    try {
      const res = await api('/api/flow', { method: 'POST', json: { name: flowName } });
      const rows = (res.steps || []).map((s) => `
        <tr>
          <td><code>${esc(s.id)}</code></td>
          <td>${esc(s.name)}</td>
          <td><span class="badge ${s.status === 'ok' ? 'badge-teal' : (s.status === 'skipped' ? 'badge-amber' : 'badge-crimson')}">${esc(s.status)}</span></td>
          <td>${s.duration_ms} ms</td>
          <td>${esc(s.detail)}</td>
        </tr>
      `).join('');
      switchTab('dashboard');
      showLastRun(
        `Flow: ${flowName} (${res.status})`,
        `<div class="table-wrap"><table><thead><tr><th>Krok</th><th>Nazwa</th><th>Status</th><th>Czas</th><th>Szczegóły</th></tr></thead><tbody>${rows}</tbody></table></div>`,
      );
      toast(`Flow '${flowName}': ${res.status}`, res.status === 'ok' ? 'ok' : 'err');
      await refreshAll();
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      setBusy(btn, false);
    }
  }
  document.getElementById('btnRunLocalCi').addEventListener('click', (e) => runNamedFlow('local-ci', e.target));
  document.getElementById('btnRunDailyBi').addEventListener('click', (e) => runNamedFlow('daily-bi', e.target));
  document.getElementById('btnRefreshAll').addEventListener('click', () => refreshAll());

  async function refreshAll() {
    await Promise.all([loadOverview(), loadFiles(), loadReadinessBanner()]);
  }

  refreshAll().catch((err) => toast(`Błąd ładowania: ${err.message}`, 'err'));
})();
