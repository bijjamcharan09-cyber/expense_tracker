/* Admin Release 1 Portal Module */
(() => {
  const $ = window.EtUtils?.$ || ((s) => document.querySelector(s));
  const esc = window.EtUtils?.escapeHtml || ((s) => String(s ?? ""));

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  async function adminApi(path, options = {}) {
    options.credentials = "same-origin";
    options.headers = options.headers || {};
    if (options.method && options.method !== "GET") {
      options.headers["X-CSRF-Token"] = getCsrfToken();
    }
    const res = await fetch("/api" + path, options);
    if (res.status === 401) {
      window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname);
      return null;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function statusBadge(status) {
    const s = String(status || "").toLowerCase();
    if (["healthy", "connected", "applied", "configured", "true", "active"].includes(s)) {
      return `<span class="badge badge-success">${esc(status)}</span>`;
    }
    if (["warning", "pending", "in-memory", "not_configured", "disabled"].includes(s)) {
      return `<span class="badge badge-warning-soft">${esc(status)}</span>`;
    }
    return `<span class="badge badge-danger">${esc(status)}</span>`;
  }

  function formatBytes(bytes) {
    const b = Number(bytes || 0);
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  }

  function setStatus(msg, isError = false) {
    const el = $("#admin-section-status");
    if (!el) return;
    if (!msg) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
    el.className = `message ${isError ? "error" : "success"}`;
    el.textContent = msg;
  }

  // --------------------------------------------------------------------------
  // 1. Admin Overview & User Management
  // --------------------------------------------------------------------------
  function initUserManagement() {
    document.querySelectorAll(".toggle-status-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const userId = btn.dataset.userId;
        try {
          await adminApi(`/admin/users/${userId}/toggle-status`, { method: "POST" });
          window.location.reload();
        } catch (err) {
          alert(err.message);
        }
      });
    });

    document.querySelectorAll(".delete-user-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const userId = btn.dataset.userId;
        const userName = btn.dataset.userName;
        if (!confirm(`Are you sure you want to permanently delete user "${userName}" and all their transactions?`)) return;
        try {
          await adminApi(`/admin/users/${userId}`, { method: "DELETE" });
          window.location.reload();
        } catch (err) {
          alert(err.message);
        }
      });
    });

    const table = $("#admin-users-table");
    if (!table) return;
    const allRows = Array.from(table.querySelectorAll("tbody tr"));
    const searchInput = $("#user-search");
    const roleFilter = $("#user-role-filter");
    const statusFilter = $("#user-status-filter");
    const pagWrap = $("#users-pagination");
    const prevBtn = $("#users-prev");
    const nextBtn = $("#users-next");
    const pageInfo = $("#users-page-info");
    const PAGE_SIZE = 10;
    let currentPage = 1;

    function applyUserFilters() {
      const q = (searchInput?.value || "").trim().toLowerCase();
      const role = roleFilter?.value || "";
      const st = statusFilter?.value || "";

      const matched = allRows.filter((row) => {
        const name = row.dataset.name || "";
        const email = row.dataset.email || "";
        const r = row.dataset.role || "";
        const s = row.dataset.status || "";
        if (q && !name.includes(q) && !email.includes(q)) return false;
        if (role && r !== role) return false;
        if (st && s !== st) return false;
        return true;
      });

      const totalPages = Math.max(1, Math.ceil(matched.length / PAGE_SIZE));
      if (currentPage > totalPages) currentPage = totalPages;
      const start = (currentPage - 1) * PAGE_SIZE;
      const visibleSet = new Set(matched.slice(start, start + PAGE_SIZE));

      allRows.forEach((r) => {
        r.hidden = !visibleSet.has(r);
      });

      if (pagWrap) {
        pagWrap.hidden = matched.length <= PAGE_SIZE;
        pageInfo.textContent = `Page ${currentPage} of ${totalPages} (${matched.length} users)`;
        prevBtn.disabled = currentPage <= 1;
        nextBtn.disabled = currentPage >= totalPages;
      }
    }

    [searchInput, roleFilter, statusFilter].forEach((el) => {
      el?.addEventListener("input", () => { currentPage = 1; applyUserFilters(); });
      el?.addEventListener("change", () => { currentPage = 1; applyUserFilters(); });
    });
    prevBtn?.addEventListener("click", () => { if (currentPage > 1) { currentPage--; applyUserFilters(); } });
    nextBtn?.addEventListener("click", () => { currentPage++; applyUserFilters(); });
    applyUserFilters();
  }

  async function loadOverviewCards() {
    const container = $("#admin-overview-cards");
    if (!container) return;
    container.innerHTML = `<div class="admin-loading">Loading system summary...</div>`;
    try {
      const data = await adminApi("/admin/overview");
      const h = data.health || {};
      const dbInfo = h.database || {};
      const sec = data.security_counts || {};
      const latestBackup = data.latest_backup;
      const audits = data.recent_audits || [];
      const errors = data.recent_errors || [];

      container.innerHTML = `
        <a href="/admin/health" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Application Health</span>
            ${statusBadge(h.app_status || "unknown")}
          </div>
          <p class="ops-card-meta">Rate limit: ${h.rate_limit_enabled ? "Enabled" : "Disabled"} · Sentry: ${h.sentry_enabled ? "Configured" : "Not configured"}</p>
        </a>
        <a href="/admin/database" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Database Connectivity</span>
            ${statusBadge(dbInfo.connected ? "connected" : "unavailable")}
          </div>
          <p class="ops-card-meta">Mode: ${esc((dbInfo.mode || "sqlite").toUpperCase())} · Schema: ${dbInfo.tables_ok ? "All tables ready" : "Incomplete"}</p>
        </a>
        <a href="/admin/audit-logs" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Recent Audit Activity</span>
            <span class="badge badge-user">${audits.length} recent</span>
          </div>
          <p class="ops-card-meta">${audits.length ? `Latest: ${esc(audits[0].action)} (${esc((audits[0].timestamp || "").slice(0, 19))})` : "No audit entries recorded yet"}</p>
        </a>
        <a href="/admin/logs" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Recent App Errors</span>
            <span class="badge ${errors.length ? "badge-danger" : "badge-success"}">${errors.length} error(s)</span>
          </div>
          <p class="ops-card-meta">${errors.length ? esc(errors[0].message) : "No errors captured in recent log buffer"}</p>
        </a>
        <a href="/admin/backups" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Latest Backup</span>
            <span class="badge ${latestBackup ? "badge-success" : "badge-warning-soft"}">${data.backup_count || 0} stored</span>
          </div>
          <p class="ops-card-meta">${latestBackup ? `${esc(latestBackup.filename)} (${formatBytes(latestBackup.size_bytes)})` : "No backups created yet"}</p>
        </a>
        <a href="/admin/security" class="ops-card">
          <div class="ops-card-top">
            <span class="ops-card-label">Security Activity</span>
            <span class="badge badge-user">${(sec.login_failed || 0)} failed logins</span>
          </div>
          <p class="ops-card-meta">Logins: ${sec.login || 0} · Registrations: ${sec.user_register || 0} · Password changes: ${sec.password_change || 0}</p>
        </a>
      `;
    } catch (err) {
      container.innerHTML = `<div class="message error">${esc(err.message)}</div>`;
    }
  }

  // --------------------------------------------------------------------------
  // 2. System Health (/admin/health)
  // --------------------------------------------------------------------------
  async function loadHealthPage() {
    const root = $("#admin-section-root");
    setStatus("");
    try {
      const d = await adminApi("/admin/health");
      const svc = d.services || {};
      const db = d.database || {};
      const perf = d.perf_config || {};
      root.innerHTML = `
        <div class="admin-stats-grid">
          <div class="stat-card">
            <span class="stat-label">Application Status</span>
            <div class="stat-badge-wrap">${statusBadge(d.status)}</div>
          </div>
          <div class="stat-card">
            <span class="stat-label">Database (${esc((db.mode || "").toUpperCase())})</span>
            <div class="stat-badge-wrap">${statusBadge(db.connected ? "connected" : "unavailable")}</div>
          </div>
          <div class="stat-card">
            <span class="stat-label">Rate Limiter</span>
            <div class="stat-badge-wrap">${statusBadge(svc.rate_limiter)}</div>
          </div>
          <div class="stat-card">
            <span class="stat-label">Error Monitoring (Sentry)</span>
            <div class="stat-badge-wrap">${statusBadge(svc.error_monitoring_sentry)}</div>
          </div>
        </div>
        <div class="table-wrap" style="margin-top: 1.25rem;">
          <table class="admin-table">
            <thead><tr><th>Component</th><th>Status / Value</th></tr></thead>
            <tbody>
              <tr><td class="font-medium">Environment</td><td>${esc(d.environment)}</td></tr>
              <tr><td class="font-medium">Schema Verification</td><td>${db.tables_ok ? "All Release 1 &amp; 2 tables present" : `Missing: ${esc((db.missing_tables || []).join(", "))}`}</td></tr>
              <tr><td class="font-medium">Rate Limit Storage</td><td>${esc(svc.rate_limit_backend)}</td></tr>
              <tr><td class="font-medium">Performance Instrumentation</td><td>${esc(svc.perf_instrumentation)} (Slow SQL &ge; ${esc(perf.slow_query_threshold_ms)} ms, Slow Req &ge; ${esc(perf.slow_request_threshold_ms)} ms)</td></tr>
              <tr><td class="font-medium">Last Checked (UTC)</td><td class="text-muted">${esc(d.checked_at)}</td></tr>
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      setStatus(err.message, true);
      root.innerHTML = "";
    }
  }

  // --------------------------------------------------------------------------
  // 3. Database Monitoring (/admin/database)
  // --------------------------------------------------------------------------
  async function loadDatabasePage() {
    const root = $("#admin-section-root");
    setStatus("");
    try {
      const d = await adminApi("/admin/database");
      const pragmas = d.pragmas || {};
      const perf = d.perf_config || {};
      const pragmaEntries = Object.entries(pragmas);

      root.innerHTML = `
        <div class="admin-stats-grid">
          <div class="stat-card">
            <span class="stat-label">Database Mode</span>
            <strong class="stat-value">${esc((d.database_mode || "").toUpperCase())}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Tables</span>
            <strong class="stat-value">${esc(d.table_count)}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Indexes</span>
            <strong class="stat-value">${esc(d.index_count)}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Slow Query Threshold</span>
            <strong class="stat-value">${esc(perf.slow_query_threshold_ms)} ms</strong>
          </div>
        </div>

        ${pragmaEntries.length ? `
        <h3 class="admin-subhead">SQLite Engine Settings</h3>
        <div class="admin-pill-row">
          ${pragmaEntries.map(([k, v]) => `<span class="admin-kv-pill"><strong>${esc(k)}:</strong> ${esc(v)}</span>`).join("")}
        </div>` : ""}

        <h3 class="admin-subhead">Tables &amp; Row Counts</h3>
        <div class="table-wrap">
          <table class="admin-table">
            <thead><tr><th>Table Name</th><th class="text-right">Row Count</th></tr></thead>
            <tbody>
              ${(d.tables || []).map((t) => `<tr><td class="font-medium">${esc(t.name)}</td><td class="text-right">${esc(t.row_count)}</td></tr>`).join("")}
            </tbody>
          </table>
        </div>

        <h3 class="admin-subhead">Active Indexes</h3>
        <div class="table-wrap">
          <table class="admin-table">
            <thead><tr><th>Index Name</th><th>Table</th></tr></thead>
            <tbody>
              ${(d.indexes || []).map((idx) => `<tr><td class="font-medium">${esc(idx.name)}</td><td class="text-muted">${esc(idx.table)}</td></tr>`).join("")}
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      setStatus(err.message, true);
      root.innerHTML = "";
    }
  }

  // --------------------------------------------------------------------------
  // 4. Audit Logs (/admin/audit-logs)
  // --------------------------------------------------------------------------
  async function loadAuditPage() {
    const root = $("#admin-section-root");
    root.innerHTML = `
      <div class="admin-toolbar">
        <input type="search" id="audit-q" class="admin-input" placeholder="Search action, entity, or metadata..." aria-label="Search audit logs">
        <select id="audit-action" class="admin-select" aria-label="Filter by action"><option value="">All Actions</option></select>
        <select id="audit-entity" class="admin-select" aria-label="Filter by entity">
          <option value="">All Entities</option>
          <option value="user">User</option>
          <option value="transaction">Transaction</option>
          <option value="excel">Excel</option>
          <option value="backup">Backup</option>
        </select>
        <select id="audit-per-page" class="admin-select" aria-label="Rows per page">
          <option value="20" selected>20 / page</option>
          <option value="50">50 / page</option>
          <option value="100">100 / page</option>
        </select>
        <button type="button" id="audit-apply" class="btn-primary btn-sm">Apply</button>
      </div>
      <div id="audit-table-wrap" class="table-wrap"><div class="admin-loading">Loading audit logs...</div></div>
      <div id="audit-pagination" class="pagination" hidden>
        <button type="button" id="audit-prev" class="btn-pagination">‹ Previous</button>
        <span id="audit-page-info" class="page-info"></span>
        <button type="button" id="audit-next" class="btn-pagination">Next ›</button>
      </div>
    `;

    let page = 1;
    let hasNext = false;
    let hasPrev = false;

    try {
      const actResp = await adminApi("/admin/audit-logs/actions");
      const sel = $("#audit-action");
      (actResp.actions || []).forEach((a) => sel.appendChild(new Option(a, a)));
    } catch (_) {}

    async function fetchLogs() {
      setStatus("");
      const q = new URLSearchParams({
        page,
        per_page: $("#audit-per-page").value,
      });
      if ($("#audit-action").value) q.set("action", $("#audit-action").value);
      if ($("#audit-entity").value) q.set("entity_type", $("#audit-entity").value);
      if ($("#audit-q").value.trim()) q.set("q", $("#audit-q").value.trim());

      try {
        const data = await adminApi("/admin/audit-logs?" + q.toString());
        const logs = data.audit_logs || [];
        const pag = data.pagination || {};
        hasNext = Boolean(pag.has_next);
        hasPrev = Boolean(pag.has_previous);

        const wrap = $("#audit-table-wrap");
        if (!logs.length) {
          wrap.innerHTML = `<div class="empty-state-small">No audit log entries match your filters.</div>`;
        } else {
          wrap.innerHTML = `
            <table class="admin-table">
              <thead>
                <tr><th>Timestamp</th><th>Action</th><th>User ID</th><th>Entity</th><th>Details</th></tr>
              </thead>
              <tbody>
                ${logs.map((l) => `
                  <tr>
                    <td class="text-sm text-muted">${esc(l.timestamp)}</td>
                    <td><span class="badge badge-user">${esc(l.action)}</span></td>
                    <td>${l.user_id != null ? "#" + esc(l.user_id) : "—"}</td>
                    <td>${esc(l.entity_type || "—")}${l.entity_id ? " #" + esc(l.entity_id) : ""}</td>
                    <td class="text-sm text-muted admin-mono-cell">${esc(l.metadata_json || "—")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          `;
        }

        const pagEl = $("#audit-pagination");
        pagEl.hidden = (pag.total_pages || 1) <= 1;
        $("#audit-page-info").textContent = `Page ${pag.current_page || 1} of ${pag.total_pages || 1} (${pag.total_records || 0} records)`;
        $("#audit-prev").disabled = !hasPrev;
        $("#audit-next").disabled = !hasNext;
      } catch (err) {
        setStatus(err.message, true);
      }
    }

    $("#audit-apply").addEventListener("click", () => { page = 1; fetchLogs(); });
    $("#audit-q").addEventListener("keydown", (e) => { if (e.key === "Enter") { page = 1; fetchLogs(); } });
    $("#audit-prev").addEventListener("click", () => { if (hasPrev) { page--; fetchLogs(); } });
    $("#audit-next").addEventListener("click", () => { if (hasNext) { page++; fetchLogs(); } });
    fetchLogs();
  }

  // --------------------------------------------------------------------------
  // 5. Application Logs (/admin/logs)
  // --------------------------------------------------------------------------
  async function loadAppLogsPage() {
    const root = $("#admin-section-root");
    root.innerHTML = `
      <div class="admin-toolbar">
        <input type="search" id="logs-q" class="admin-input" placeholder="Filter log message or logger..." aria-label="Search logs">
        <select id="logs-level" class="admin-select" aria-label="Filter by severity">
          <option value="">All Levels</option>
          <option value="ERROR">ERROR</option>
          <option value="WARNING">WARNING</option>
          <option value="INFO">INFO</option>
        </select>
        <button type="button" id="logs-apply" class="btn-primary btn-sm">Filter</button>
      </div>
      <div id="logs-meta" class="admin-pill-row"></div>
      <div id="logs-table-wrap" class="table-wrap"><div class="admin-loading">Loading logs...</div></div>
    `;

    async function fetchLogs() {
      setStatus("");
      const q = new URLSearchParams({ limit: "100" });
      if ($("#logs-level").value) q.set("level", $("#logs-level").value);
      if ($("#logs-q").value.trim()) q.set("q", $("#logs-q").value.trim());

      try {
        const d = await adminApi("/admin/logs?" + q.toString());
        $("#logs-meta").innerHTML = `
          <span class="admin-kv-pill"><strong>Log Level:</strong> ${esc(d.log_level)}</span>
          <span class="admin-kv-pill"><strong>Format:</strong> ${esc(d.log_format)}</span>
          <span class="admin-kv-pill"><strong>Sentry:</strong> ${d.sentry_enabled ? "Configured" : "Not configured"}</span>
        `;
        const logs = d.logs || [];
        const wrap = $("#logs-table-wrap");
        if (!logs.length) {
          wrap.innerHTML = `<div class="empty-state-small">No matching log records in the in-memory buffer.</div>`;
          return;
        }
        wrap.innerHTML = `
          <table class="admin-table">
            <thead><tr><th>Timestamp</th><th>Severity</th><th>Logger</th><th>Req ID</th><th>Message</th></tr></thead>
            <tbody>
              ${logs.map((l) => `
                <tr>
                  <td class="text-sm text-muted">${esc(l.timestamp)}</td>
                  <td>${statusBadge(l.level === "ERROR" || l.level === "CRITICAL" ? l.level : l.level === "WARNING" ? "warning" : "healthy")}</td>
                  <td class="text-sm">${esc(l.logger)}</td>
                  <td class="text-sm text-muted">${esc(l.request_id)}</td>
                  <td class="text-sm admin-mono-cell">${esc(l.message)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        `;
      } catch (err) {
        setStatus(err.message, true);
      }
    }

    $("#logs-apply").addEventListener("click", fetchLogs);
    $("#logs-level").addEventListener("change", fetchLogs);
    $("#logs-q").addEventListener("keydown", (e) => { if (e.key === "Enter") fetchLogs(); });
    fetchLogs();
  }

  // --------------------------------------------------------------------------
  // 6. Security Monitoring (/admin/security)
  // --------------------------------------------------------------------------
  async function loadSecurityPage() {
    const root = $("#admin-section-root");
    setStatus("");
    try {
      const d = await adminApi("/admin/security");
      const rl = d.rate_limiting || {};
      const ss = d.session_security || {};
      const counts = d.security_counts || {};
      const events = d.recent_events || [];

      root.innerHTML = `
        <div class="admin-stats-grid">
          <div class="stat-card">
            <span class="stat-label">Rate Limiting</span>
            <div class="stat-badge-wrap">${statusBadge(rl.enabled ? "healthy" : "disabled")}</div>
          </div>
          <div class="stat-card">
            <span class="stat-label">Successful Logins</span>
            <strong class="stat-value text-success">${counts.login || 0}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Failed Logins</span>
            <strong class="stat-value ${(counts.login_failed || 0) > 0 ? "expense" : ""}">${counts.login_failed || 0}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Password Changes</span>
            <strong class="stat-value">${counts.password_change || 0}</strong>
          </div>
        </div>

        <h3 class="admin-subhead">Rate Limiter &amp; Session Protections</h3>
        <div class="admin-pill-row">
          <span class="admin-kv-pill"><strong>Storage:</strong> ${esc(rl.storage_backend)}</span>
          <span class="admin-kv-pill"><strong>Trusted Proxy:</strong> ${rl.trusted_proxy ? "Yes" : "No"}</span>
          <span class="admin-kv-pill"><strong>Cookie HttpOnly:</strong> ${ss.cookie_httponly ? "True" : "False"}</span>
          <span class="admin-kv-pill"><strong>SameSite:</strong> ${esc(ss.cookie_samesite)}</span>
          <span class="admin-kv-pill"><strong>Secure Cookie:</strong> ${ss.cookie_secure ? "True" : "False"}</span>
        </div>

        <h3 class="admin-subhead">Protected Endpoints</h3>
        <div class="admin-pill-row">
          ${(rl.endpoints_protected || []).map((ep) => `<span class="admin-kv-pill">${esc(ep)}</span>`).join("")}
        </div>

        <h3 class="admin-subhead">Recent Security Events</h3>
        <div class="table-wrap">
          ${events.length ? `
          <table class="admin-table">
            <thead><tr><th>Timestamp</th><th>Event</th><th>User ID</th><th>Metadata</th></tr></thead>
            <tbody>
              ${events.map((ev) => `
                <tr>
                  <td class="text-sm text-muted">${esc(ev.timestamp)}</td>
                  <td>${statusBadge(ev.action === "login_failed" ? "failed" : ev.action)}</td>
                  <td>${ev.user_id != null ? "#" + esc(ev.user_id) : "—"}</td>
                  <td class="text-sm text-muted admin-mono-cell">${esc(ev.metadata_json || "—")}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>` : `<div class="empty-state-small">No security audit events recorded yet.</div>`}
        </div>
      `;
    } catch (err) {
      setStatus(err.message, true);
      root.innerHTML = "";
    }
  }

  // --------------------------------------------------------------------------
  // 7. Backup Management (/admin/backups)
  // --------------------------------------------------------------------------
  async function loadBackupsPage() {
    const root = $("#admin-section-root");
    setStatus("");
    try {
      const d = await adminApi("/admin/backups");
      const backups = d.backups || [];
      root.innerHTML = `
        <div class="admin-toolbar">
          <span class="admin-kv-pill"><strong>Active Mode:</strong> ${esc((d.database_mode || "").toUpperCase())}</span>
          <button type="button" id="btn-trigger-backup" class="btn-primary btn-sm">Create Backup Now</button>
        </div>
        <div class="table-wrap">
          ${backups.length ? `
          <table class="admin-table">
            <thead><tr><th>Filename</th><th>Size</th><th>Created (UTC)</th><th class="text-right">Actions</th></tr></thead>
            <tbody>
              ${backups.map((b) => `
                <tr>
                  <td class="font-medium">${esc(b.filename)}</td>
                  <td>${formatBytes(b.size_bytes)}</td>
                  <td class="text-sm text-muted">${esc(b.created_at)}</td>
                  <td class="text-right">
                    <button type="button" class="btn-sm btn-outline verify-backup-btn" data-filename="${esc(b.filename)}">Verify Integrity</button>
                  </td>
                </tr>
              `).join("")}
            </tbody>
          </table>` : `<div class="empty-state-small">No backup files found in the backup directory yet.</div>`}
        </div>
      `;

      $("#btn-trigger-backup")?.addEventListener("click", async () => {
        if (!confirm("Create a new database backup now? Existing data will not be modified.")) return;
        const btn = $("#btn-trigger-backup");
        btn.disabled = true;
        btn.textContent = "Backing up...";
        try {
          const res = await adminApi("/admin/backups", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ confirm: true }),
          });
          setStatus(`Backup created: ${res.filename} (SHA256: ${(res.checksum || "").slice(0, 16)}...)`);
          await loadBackupsPage();
        } catch (err) {
          setStatus(err.message, true);
          btn.disabled = false;
          btn.textContent = "Create Backup Now";
        }
      });

      document.querySelectorAll(".verify-backup-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const filename = btn.dataset.filename;
          btn.disabled = true;
          try {
            const res = await adminApi("/admin/backups/verify", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ filename }),
            });
            setStatus(`Verified ${res.filename}: integrity_ok=${res.integrity_ok}, SHA256=${(res.checksum || "").slice(0, 16)}...`);
          } catch (err) {
            setStatus(err.message, true);
          } finally {
            btn.disabled = false;
          }
        });
      });
    } catch (err) {
      setStatus(err.message, true);
      root.innerHTML = "";
    }
  }

  // --------------------------------------------------------------------------
  // 8. Migration History (/admin/migrations)
  // --------------------------------------------------------------------------
  async function loadMigrationsPage() {
    const root = $("#admin-section-root");
    setStatus("");
    try {
      const d = await adminApi("/admin/migrations");
      const list = d.migrations || [];
      root.innerHTML = `
        <div class="admin-stats-grid">
          <div class="stat-card">
            <span class="stat-label">Database Mode</span>
            <strong class="stat-value">${esc((d.database_mode || "").toUpperCase())}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Applied Migrations</span>
            <strong class="stat-value text-success">${esc(d.applied_count)}</strong>
          </div>
          <div class="stat-card">
            <span class="stat-label">Pending Migrations</span>
            <strong class="stat-value ${d.pending_count ? "expense" : ""}">${esc(d.pending_count)}</strong>
          </div>
        </div>
        <div class="table-wrap" style="margin-top: 1.25rem;">
          ${list.length ? `
          <table class="admin-table">
            <thead><tr><th>Version</th><th>Name</th><th>Status</th><th>Applied At</th><th>Checksum</th></tr></thead>
            <tbody>
              ${list.map((m) => `
                <tr>
                  <td class="font-medium">${esc(m.version)}</td>
                  <td>${esc(m.name)}</td>
                  <td>${statusBadge(m.status)}</td>
                  <td class="text-sm text-muted">${esc(m.applied_at || "—")}</td>
                  <td class="text-sm text-muted admin-mono-cell">${esc((m.checksum || "").slice(0, 16))}${m.checksum ? "..." : ""}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>` : `<div class="empty-state-small">No migration files discovered.</div>`}
        </div>
      `;
    } catch (err) {
      setStatus(err.message, true);
      root.innerHTML = "";
    }
  }

  // --------------------------------------------------------------------------
  // Router
  // --------------------------------------------------------------------------
  document.addEventListener("DOMContentLoaded", () => {
    const main = $(".admin-main");
    if (!main) return;
    const page = main.dataset.adminPage || "overview";

    const loaders = {
      overview: () => { initUserManagement(); loadOverviewCards(); },
      health: loadHealthPage,
      database: loadDatabasePage,
      audit: loadAuditPage,
      logs: loadAppLogsPage,
      security: loadSecurityPage,
      backups: loadBackupsPage,
      migrations: loadMigrationsPage,
    };

    const run = loaders[page];
    if (run) run();

    $("#btn-refresh-overview")?.addEventListener("click", loadOverviewCards);
    $("#btn-refresh-section")?.addEventListener("click", () => {
      if (run) run();
    });
  });
})();
