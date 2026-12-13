/**
 * Zigbee Universal Migrator — DomoLink-style Admin Sidebar Panel
 * Zero external CDN dependencies. Strict _escapeHtml() sanitization on all dynamic strings.
 */

const ACCENT = "#38bdf8";
const ACCENT_GLOW = "rgba(56, 189, 248, 0.22)";

function _escapeHtml(val) {
  if (val === null || val === undefined) return "";
  return String(val)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function _renderLogoSvg() {
  return `
    <svg width="36" height="36" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg" style="flex-shrink:0;">
      <rect x="2" y="2" width="60" height="60" rx="14" fill="#0d1117" stroke="#38bdf8" stroke-width="2.5"/>
      <path d="M18 20H46L18 44H46" stroke="#38bdf8" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="18" cy="20" r="4" fill="#38bdf8"/>
      <circle cx="46" cy="20" r="4" fill="#34d399"/>
      <circle cx="18" cy="44" r="4" fill="#34d399"/>
      <circle cx="46" cy="44" r="4" fill="#38bdf8"/>
      <circle cx="32" cy="32" r="3.5" fill="#f0f6fc"/>
    </svg>
  `;
}

class ZigbeeMigratorPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._narrow = false;
    this._activeTab = "audit";
    this._audit = null;
    this._diff = null;
    this._report = null;
    this._progress = null;
    this._pairingState = null;
    this._pairingCandidates = [];
    this._sniffedDps = [];
    this._snifferIeee = "";
    this._busy = false;
    this._toast = null;
    this._unsubs = [];

    // Form state
    this._srcStack = "zha";
    this._tgtStack = "zigbee2mqtt";
    this._margin = 2500;
    this._autoQuirks = true;
    this._bundlePath = "/config/.storage/zigbee_export.zbmig";
    this._bundlePassword = "";
    this._extArchivePath = "";
    this._autoDownloadBackup = true;
    this._lastRestoreResult = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first && hass) {
      this._subscribeEvents();
      this._loadAudit();
    }
  }

  set narrow(val) {
    this._narrow = Boolean(val);
    this._render();
  }

  disconnectedCallback() {
    for (const unsub of this._unsubs) {
      try {
        if (typeof unsub === "function") unsub();
      } catch (_e) {
        // ignore
      }
    }
    this._unsubs = [];
  }

  async _subscribeEvents() {
    if (!this._hass?.connection) return;
    const events = [
      ["zigbee_migrator_migration_progress", (ev) => {
        this._progress = ev.data || null;
        this._render();
      }],
      ["zigbee_migrator_pairing_match", (ev) => {
        if (ev.data) {
          this._pairingCandidates.unshift(ev.data);
          this._pairingCandidates = this._pairingCandidates.slice(0, 15);
          this._render();
        }
      }],
      ["zigbee_migrator_dp_sniffed", (ev) => {
        const dp = ev.data?.dp;
        if (dp) {
          const idx = this._sniffedDps.findIndex((d) => d.dp_id === dp.dp_id);
          if (idx >= 0) this._sniffedDps[idx] = dp;
          else this._sniffedDps.push(dp);
          this._sniffedDps.sort((a, b) => a.dp_id - b.dp_id);
          this._render();
        }
      }],
    ];
    for (const [evType, handler] of events) {
      try {
        const unsub = await this._hass.connection.subscribeEvents(handler, evType);
        this._unsubs.push(unsub);
      } catch (_e) {
        // ignore
      }
    }
  }

  _showToast(msg) {
    this._toast = msg;
    this._render();
    setTimeout(() => {
      if (this._toast === msg) {
        this._toast = null;
        this._render();
      }
    }, 4500);
  }

  async _ws(type, payload = {}) {
    if (!this._hass) throw new Error("Home Assistant non connecté");
    return await this._hass.callWS({ type, ...payload });
  }

  async _loadAudit() {
    this._busy = true;
    this._render();
    try {
      this._audit = await this._ws("zigbee_migrator/audit");
    } catch (err) {
      this._showToast(`Erreur audit : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _runDiff() {
    this._busy = true;
    this._render();
    try {
      this._diff = await this._ws("zigbee_migrator/diff", {
        source_stack: this._srcStack,
        target_stack: this._tgtStack,
      });
      this._showToast("Aperçu & compatibilité matérielle calculés");
    } catch (err) {
      this._showToast(`Erreur diff : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _downloadPcBackup() {
    if (!this._hass?.fetchWithAuth) {
      this._showToast("fetchWithAuth indisponible dans cette version de HA.");
      return false;
    }
    this._busy = true;
    this._render();
    try {
      const resp = await this._hass.fetchWithAuth("/api/zigbee_migrator/backup/download");
      if (!resp.ok) {
        const txt = await resp.text();
        throw new Error(txt || `HTTP ${resp.status}`);
      }
      const cd = resp.headers.get("Content-Disposition") || "";
      const match = cd.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : `ha_zigbee_backup_${Date.now()}.zip`;
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      this._showToast(`Sauvegarde téléchargée sur votre PC/Mac : ${filename}`);
      return true;
    } catch (err) {
      this._showToast(`Erreur sauvegarde PC/Mac : ${err?.message || err}`);
      return false;
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _restorePcBackup(file) {
    if (!file) {
      this._showToast("Sélectionnez d'abord un fichier .zip de sauvegarde.");
      return;
    }
    if (!this._hass?.fetchWithAuth) return;
    this._busy = true;
    this._render();
    try {
      const fd = new FormData();
      fd.append("file", file);
      const resp = await this._hass.fetchWithAuth("/api/zigbee_migrator/backup/restore", {
        method: "POST",
        body: fd,
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data?.error || `HTTP ${resp.status}`);
      }
      this._lastRestoreResult = data;
      this._showToast(
        `Restauration réussie (${(data.restored_files || []).length} fichiers). Redémarrez Home Assistant / vos add-ons Zigbee.`
      );
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur restauration : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _runMigration() {
    if (this._autoDownloadBackup) {
      const ok = await this._downloadPcBackup();
      if (!ok) {
        this._showToast("Migration annulée : la sauvegarde préalable sur PC/Mac a échoué.");
        return;
      }
    }
    this._busy = true;
    this._render();
    try {
      this._report = await this._ws("zigbee_migrator/migrate", {
        source_stack: this._srcStack,
        target_stack: this._tgtStack,
        frame_counter_margin: Number(this._margin) || 2500,
        auto_generate_quirks: this._autoQuirks,
        remap_entities: true,
        ...(this._extArchivePath ? { external_archive_path: this._extArchivePath } : {}),
      });
      this._showToast(
        this._report?.success
          ? "Migration terminée avec succès !"
          : "Migration échouée : rollback atomique effectué."
      );
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur migration : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _runExport() {
    if (!this._bundlePassword) {
      this._showToast("Veuillez saisir un mot de passe de chiffrement.");
      return;
    }
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/export", {
        source_stack: this._srcStack,
        output_path: this._bundlePath,
        password: this._bundlePassword,
        frame_counter_margin: Number(this._margin) || 2500,
      });
      this._showToast(`Archive chiffrée créée : ${res.path} (${res.device_count} appareils)`);
    } catch (err) {
      this._showToast(`Erreur export : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _runImport() {
    if (!this._bundlePassword) {
      this._showToast("Veuillez saisir le mot de passe de déchiffrement.");
      return;
    }
    this._busy = true;
    this._render();
    try {
      this._report = await this._ws("zigbee_migrator/import", {
        bundle_path: this._bundlePath,
        password: this._bundlePassword,
        target_stack: this._tgtStack,
        frame_counter_margin: Number(this._margin) || 2500,
        auto_generate_quirks: this._autoQuirks,
      });
      this._showToast(
        this._report?.success ? "Import .zbmig terminé !" : "Échec import : rollback effectué."
      );
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur import : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _startPairing() {
    this._busy = true;
    this._render();
    try {
      this._pairingState = await this._ws("zigbee_migrator/pairing/start", {
        target_stack: this._tgtStack,
      });
      this._pairingCandidates = [];
      this._showToast("Mode ré-appairage guidé actif. Appairez vos appareils.");
    } catch (err) {
      this._showToast(`Erreur pairing : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _stopPairing() {
    try {
      await this._ws("zigbee_migrator/pairing/stop");
      this._pairingState = null;
      this._showToast("Session de ré-appairage arrêtée.");
      this._render();
    } catch (err) {
      this._showToast(`Erreur : ${err?.message || err}`);
    }
  }

  async _confirmPairing(sourceId, targetDeviceId) {
    if (!targetDeviceId) {
      this._showToast("ID appareil cible manquant.");
      return;
    }
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/pairing/confirm", {
        source_internal_id: sourceId,
        target_device_id: targetDeviceId,
        keep_legacy: true,
      });
      if (this._pairingState) {
        this._pairingState.progress = res.progress;
        this._pairingState.pending_devices = (this._pairingState.pending_devices || []).filter(
          (d) => d.internal_id !== sourceId
        );
      }
      this._showToast(`Appareil migré (${res.progress?.label || "OK"})`);
    } catch (err) {
      this._showToast(`Erreur confirmation : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _startSniffer() {
    if (!this._snifferIeee) {
      this._showToast("Saisissez l'adresse IEEE de l'appareil Tuya.");
      return;
    }
    this._sniffedDps = [];
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/dp_sniffer/start", {
        ieee_address: this._snifferIeee,
        duration_seconds: 30,
      });
      this._sniffedDps = res.data_points || [];
      this._showToast(`Sniffing terminé : ${this._sniffedDps.length} DP observé(s).`);
    } catch (err) {
      this._showToast(`Erreur sniffer : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _generateQuirkFromSniffer() {
    const manuf = this.shadowRoot?.getElementById("q-manuf")?.value?.trim() || "_TZE200_custom";
    const model = this.shadowRoot?.getElementById("q-model")?.value?.trim() || "TS0601";
    const roles = {};
    for (const dp of this._sniffedDps) {
      const sel = this.shadowRoot?.getElementById(`dp-role-${dp.dp_id}`);
      if (sel && sel.value) roles[dp.dp_id] = sel.value;
    }
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/quirk/generate", {
        target_stack: this._tgtStack,
        manufacturer: manuf,
        model,
        ieee_address: this._snifferIeee || undefined,
        role_assignments: Object.keys(roles).length ? roles : undefined,
      });
      this._showToast(`Fichier généré : ${res.generated_path}`);
    } catch (err) {
      this._showToast(`Erreur génération : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _rollback(snapshotPath) {
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/rollback", { snapshot_path: snapshotPath });
      this._showToast(`Rollback effectué (${(res.restored_files || []).length} fichiers restaurés)`);
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur rollback : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _renderAuditTab() {
    const a = this._audit;
    if (!a) {
      return `<div class="card"><div class="sub">Chargement de l'audit système...</div></div>`;
    }
    const coords = a.coordinators || [];
    const stacks = a.available_stacks || {};
    const snaps = a.snapshots || [];

    return `
      <div class="grid">
        <div class="card">
          <div class="kpi-label">Coordinateurs détectés</div>
          <div class="kpi-val">${coords.length}</div>
          <div class="kpi-meta">${coords.map((c) => `<code>${_escapeHtml(c.chip_family)}</code>`).join(" ") || "Aucun"}</div>
        </div>
        <div class="card">
          <div class="kpi-label">Piles Zigbee actives</div>
          <div class="kpi-val">${Object.values(stacks).filter(Boolean).length} / ${Object.keys(stacks).length}</div>
          <div class="kpi-meta">${Object.entries(stacks).map(([k, v]) => `<span class="${v ? "pill-ok" : "sub"}">${_escapeHtml(k)}</span>`).join(" • ")}</div>
        </div>
        <div class="card">
          <div class="kpi-label">Hubs propriétaires</div>
          <div class="kpi-val">${a.proprietary_devices_count || 0}</div>
          <div class="kpi-meta">Appareils Hue / Aqara / Tuya / Trådfri</div>
        </div>
        <div class="card">
          <div class="kpi-label">Snapshots de sécurité</div>
          <div class="kpi-val">${snaps.length}</div>
          <div class="kpi-meta">Stockés dans <code>.storage/zigbee_migrator_backups</code></div>
        </div>
      </div>

      <div class="card" style="margin-top:16px;">
        <h3 style="margin:0 0 8px;">Matériel & Coordinateurs USB / Réseau</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Nom</th><th>Chemin</th><th>Puce</th><th>Spoofing IEEE</th></tr></thead>
            <tbody>
              ${coords.length ? coords.map((c) => `
                <tr>
                  <td>${_escapeHtml(c.name)}</td>
                  <td><code>${_escapeHtml(c.path)}</code></td>
                  <td><code>${_escapeHtml(c.chip_family)}</code></td>
                  <td>${c.supports_ieee_write ? '<span class="pill-ok">Supporté</span>' : '<span class="sub">Non requis / EEPROM</span>'}</td>
                </tr>
              `).join("") : '<tr><td colspan="4" class="sub">Aucun coordinateur série détecté localement.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card" style="margin-top:16px;">
        <h3 style="margin:0 0 8px;">Sauvegarde & Restauration sur PC / Mac (.zip)</h3>
        <div class="sub" style="margin-bottom:12px;">
          Téléchargez une archive complète de toutes vos intégrations Zigbee présentes (ZHA <code>zigbee.db</code>, Zigbee2MQTT, deCONZ <code>zll.db</code>, ZiGate, Quirks, Converters et registres HA) avant toute manipulation.
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
          <button id="btn-pc-download" class="primary" ${this._busy ? "disabled" : ""}>Télécharger la sauvegarde (.zip) sur PC / Mac</button>
          <input id="inp-pc-restore" type="file" accept=".zip" style="font-size:12px;color:#8b949e;" />
          <button id="btn-pc-restore" class="danger" ${this._busy ? "disabled" : ""}>Restaurer depuis ce .zip</button>
        </div>
        ${this._lastRestoreResult ? `
          <div style="margin-top:10px;padding:10px;border-radius:10px;background:rgba(52,211,153,0.1);border:1px solid rgba(52,211,153,0.35);font-size:12px;">
            <span class="pill-ok">Restauration effectuée :</span> ${(this._lastRestoreResult.restored_files || []).length} fichier(s) restauré(s).
            Snapshot de sécurité créé : <code>${_escapeHtml(this._lastRestoreResult.pre_restore_snapshot)}</code>. Redémarrez Home Assistant.
          </div>
        ` : ""}
      </div>

      <div class="card" style="margin-top:16px;">
        <h3 style="margin:0 0 8px;">Snapshots & Rollback atomique</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Date</th><th>Label</th><th>Fichiers</th><th>Action</th></tr></thead>
            <tbody>
              ${snaps.length ? snaps.map((s) => `
                <tr>
                  <td>${_escapeHtml(s.created_at)}</td>
                  <td><code>${_escapeHtml(s.label)}</code></td>
                  <td>${_escapeHtml(s.file_count)}</td>
                  <td><button class="danger btn-rollback" data-path="${_escapeHtml(s.path)}">Restaurer</button></td>
                </tr>
              `).join("") : '<tr><td colspan="4" class="sub">Aucun snapshot enregistré pour le moment.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _renderMigrateTab() {
    const stackOpts = ["zha", "zigbee2mqtt", "deconz", "zigate", "jeedom_zigbee", "jeedom_z2m", "domoticz", "iobroker"];
    const tgtOpts = ["zha", "zigbee2mqtt", "deconz"];

    return `
      <div class="card">
        <h3 style="margin:0 0 12px;">Migration Réseau Sans Ré-appairage</h3>
        <div class="grid">
          <div>
            <div class="kpi-label">Pile Source</div>
            <select id="sel-src" style="width:100%;margin-top:6px;">
              ${stackOpts.map((s) => `<option value="${s}" ${this._srcStack === s ? "selected" : ""}>${s}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Pile Cible</div>
            <select id="sel-tgt" style="width:100%;margin-top:6px;">
              ${tgtOpts.map((s) => `<option value="${s}" ${this._tgtStack === s ? "selected" : ""}>${s}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Marge Frame Counter</div>
            <input id="inp-margin" type="number" value="${_escapeHtml(this._margin)}" style="width:100%;margin-top:6px;" />
          </div>
          <div>
            <div class="kpi-label">Archive externe (Jeedom/Domoticz/ioBroker)</div>
            <input id="inp-ext" type="text" placeholder="/config/backup.zip (optionnel)" value="${_escapeHtml(this._extArchivePath)}" style="width:100%;margin-top:6px;" />
          </div>
        </div>
        <div style="margin-top:14px;">
          <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;">
            <input id="chk-auto-pc-backup" type="checkbox" ${this._autoDownloadBackup ? "checked" : ""} />
            Télécharger automatiquement une sauvegarde complète (.zip) sur mon PC / Mac avant de démarrer
          </label>
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:16px;">
          <button id="btn-diff" ${this._busy ? "disabled" : ""}>Analyser / Aperçu Diff</button>
          <button id="btn-migrate" class="primary" ${this._busy ? "disabled" : ""}>Lancer la Migration Complète</button>
        </div>
        ${this._progress ? `
          <div style="margin-top:14px;padding:12px;border-radius:10px;background:rgba(56,189,248,0.08);border:1px solid rgba(56,189,248,0.3);">
            <strong>${_escapeHtml(this._progress.stage || "Progression")}</strong> : ${_escapeHtml(this._progress.detail || this._progress.label || "")}
            ${this._progress.percent !== undefined ? ` (${_escapeHtml(this._progress.percent)}%)` : ""}
          </div>
        ` : ""}
      </div>

      ${this._diff ? `
        <div class="card" style="margin-top:16px;">
          <h3 style="margin:0 0 8px;">Aperçu Pré-Migration (${(this._diff.devices || []).length} appareils)</h3>
          <div class="sub">PAN ID: <code>${_escapeHtml(this._diff.network?.pan_id)}</code> • Canal: <code>${_escapeHtml(this._diff.network?.channel)}</code> • IEEE: <code>${_escapeHtml(this._diff.network?.coordinator_ieee)}</code></div>
          ${(this._diff.hardware_compatibility?.warnings || []).map((w) => `<div style="margin-top:8px;color:#fbbf24;font-size:12px;">⚠ ${_escapeHtml(w)}</div>`).join("")}
        </div>
      ` : ""}

      ${this._report ? `
        <div class="card" style="margin-top:16px;">
          <h3 style="margin:0 0 8px;">Rapport Post-Migration</h3>
          <div>Statut : ${this._report.success ? '<span class="pill-ok">Succès</span>' : '<span class="pill-ko">Échec (Rollback)</span>'}</div>
          <div class="sub" style="margin-top:6px;">Entités migrées : ${(this._report.migrated_entities || []).length} • Orphelines : ${(this._report.orphaned_entities || []).length} • Quirks générés : ${(this._report.generated_quirks || []).length}</div>
          ${(this._report.errors || []).map((e) => `<div class="pill-ko" style="margin-top:6px;">${_escapeHtml(e)}</div>`).join("")}
        </div>
      ` : ""}
    `;
  }

  _renderBundleTab() {
    return `
      <div class="card">
        <h3 style="margin:0 0 12px;">Migration Inter-Machines Chiffrée (.zbmig AES-256-GCM)</h3>
        <div class="grid">
          <div>
            <div class="kpi-label">Chemin du fichier .zbmig</div>
            <input id="inp-bpath" type="text" value="${_escapeHtml(this._bundlePath)}" style="width:100%;margin-top:6px;" />
          </div>
          <div>
            <div class="kpi-label">Mot de passe de chiffrement</div>
            <input id="inp-bpass" type="password" value="${_escapeHtml(this._bundlePassword)}" placeholder="Mot de passe robuste" style="width:100%;margin-top:6px;" />
          </div>
        </div>
        <div style="margin-top:14px;">
          <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;">
            <input id="chk-auto-pc-backup" type="checkbox" ${this._autoDownloadBackup ? "checked" : ""} />
            Télécharger automatiquement une sauvegarde complète (.zip) sur mon PC / Mac avant de démarrer
          </label>
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:16px;">
          <button id="btn-export" class="primary" ${this._busy ? "disabled" : ""}>Exporter (${_escapeHtml(this._srcStack)}) → .zbmig</button>
          <button id="btn-import" ${this._busy ? "disabled" : ""}>Importer .zbmig → (${_escapeHtml(this._tgtStack)})</button>
        </div>
      </div>
    `;
  }

  _renderPairingTab() {
    const pending = this._pairingState?.pending_devices || [];
    const prog = this._pairingState?.progress;
    return `
      <div class="card">
        <h3 style="margin:0 0 10px;">Assistant Ré-appairage Guidé (Hubs Propriétaires → ${_escapeHtml(this._tgtStack)})</h3>
        <div style="display:flex;gap:10px;flex-wrap:wrap;">
          <button id="btn-pair-start" class="primary" ${this._busy ? "disabled" : ""}>Démarrer la session Live</button>
          <button id="btn-pair-stop" class="danger">Arrêter</button>
        </div>
        ${prog ? `<div style="margin-top:12px;" class="pill-ok">${_escapeHtml(prog.label)}</div>` : ""}
      </div>

      ${this._pairingCandidates.length ? `
        <div class="card" style="margin-top:16px;">
          <h3 style="margin:0 0 8px;">Nouveaux appareils détectés en direct</h3>
          ${this._pairingCandidates.map((c) => `
            <div style="padding:10px;border-bottom:1px solid rgba(255,255,255,0.08);">
              <strong>${_escapeHtml(c.manufacturer)} ${_escapeHtml(c.model)}</strong> (<code>${_escapeHtml(c.ieee_address)}</code>)
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
                ${(c.suggested_matches || []).map((m) => `
                  <button class="btn-confirm-pair primary" data-src="${_escapeHtml(m.source_internal_id)}" data-tgt="${_escapeHtml(c.target_device_id)}">
                    Associer à "${_escapeHtml(m.source_name)}" (${Math.round((m.confidence || 0) * 100)}%)
                  </button>
                `).join("") || '<span class="sub">Aucune correspondance auto — sélectionnez ci-dessous</span>'}
              </div>
            </div>
          `).join("")}
        </div>
      ` : ""}

      <div class="card" style="margin-top:16px;">
        <h3 style="margin:0 0 8px;">Appareils en attente (${pending.length})</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Nom</th><th>Hub</th><th>Pièce</th><th>Modèle</th></tr></thead>
            <tbody>
              ${pending.length ? pending.slice(0, 50).map((d) => `
                <tr>
                  <td>${_escapeHtml(d.custom_name || d.original_name)}</td>
                  <td><code>${_escapeHtml(d.source_domain)}</code></td>
                  <td>${_escapeHtml(d.area_name || "—")}</td>
                  <td>${_escapeHtml(d.manufacturer)} ${_escapeHtml(d.model)}</td>
                </tr>
              `).join("") : '<tr><td colspan="4" class="sub">Démarrez une session pour lister les appareils Hue/Aqara/Tuya/Trådfri.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _renderQuirksTab() {
    const roles = ["", "presence", "motion", "contact", "illuminance", "temperature", "humidity", "battery", "power", "energy", "target_distance", "sensitivity", "switch", "mode"];
    return `
      <div class="card">
        <h3 style="margin:0 0 12px;">Sniffer Tuya 0xEF00 & Générateur Quirk v2 / External Converter</h3>
        <div class="grid">
          <div>
            <div class="kpi-label">Adresse IEEE cible</div>
            <input id="inp-sniff-ieee" type="text" placeholder="a4:c1:38:12:34:56:78:90" value="${_escapeHtml(this._snifferIeee)}" style="width:100%;margin-top:6px;" />
          </div>
          <div>
            <div class="kpi-label">Fabricant (Manufacturer)</div>
            <input id="q-manuf" type="text" value="_TZE200_ztc6ggyl" style="width:100%;margin-top:6px;" />
          </div>
          <div>
            <div class="kpi-label">Modèle</div>
            <input id="q-model" type="text" value="TS0601" style="width:100%;margin-top:6px;" />
          </div>
        </div>
        <div style="margin-top:14px;">
          <label style="display:inline-flex;align-items:center;gap:8px;font-size:13px;cursor:pointer;">
            <input id="chk-auto-pc-backup" type="checkbox" ${this._autoDownloadBackup ? "checked" : ""} />
            Télécharger automatiquement une sauvegarde complète (.zip) sur mon PC / Mac avant de démarrer
          </label>
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:16px;">
          <button id="btn-sniff" class="primary" ${this._busy ? "disabled" : ""}>Écouter 0xEF00 (30s)</button>
          <button id="btn-gen-quirk" ${this._busy ? "disabled" : ""}>Compiler pour ${_escapeHtml(this._tgtStack)}</button>
        </div>

        <div class="table-wrap" style="margin-top:14px;">
          <table>
            <thead><tr><th>DP ID</th><th>Type</th><th>Valeur</th><th>Min / Max</th><th>Rôle HA</th></tr></thead>
            <tbody>
              ${this._sniffedDps.length ? this._sniffedDps.map((dp) => `
                <tr>
                  <td><code>DP ${dp.dp_id}</code></td>
                  <td>${_escapeHtml(dp.dp_type)}</td>
                  <td><code>${_escapeHtml(dp.last_value)}</code></td>
                  <td>${_escapeHtml(dp.min_value ?? "—")} / ${_escapeHtml(dp.max_value ?? "—")}</td>
                  <td>
                    <select id="dp-role-${dp.dp_id}">
                      ${roles.map((r) => `<option value="${r}">${r || "Ignorer"}</option>`).join("")}
                    </select>
                  </td>
                </tr>
              `).join("") : '<tr><td colspan="5" class="sub">Aucun DataPoint sniffé pour le moment.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  _render() {
    if (!this.shadowRoot) return;
    const tabs = [
      ["audit", "Audit & Matériel"],
      ["migrate", "Migration Pile ↔ Pile"],
      ["bundle", "Import / Export .zbmig"],
      ["pairing", "Ré-appairage Guidé"],
      ["quirks", "Quirks & Sniffer 0xEF00"],
    ];

    let body = "";
    if (this._activeTab === "audit") body = this._renderAuditTab();
    else if (this._activeTab === "migrate") body = this._renderMigrateTab();
    else if (this._activeTab === "bundle") body = this._renderBundleTab();
    else if (this._activeTab === "pairing") body = this._renderPairingTab();
    else if (this._activeTab === "quirks") body = this._renderQuirksTab();

    this.shadowRoot.innerHTML = `
      <style>
        *, *::before, *::after { box-sizing: border-box; }
        :host {
          display: block;
          min-height: 100vh;
          overflow-x: hidden;
          background: radial-gradient(circle at 15% 0%, ${ACCENT_GLOW}, transparent 42%), #0d1117;
          color: #e6edf3;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          --accent: ${ACCENT};
        }
        .ha-header {
          display: none; align-items: center; gap: 12px; position: sticky; top: 0; z-index: 30;
          padding: calc(8px + env(safe-area-inset-top, 0px)) 14px 8px;
          background: rgba(13, 17, 23, 0.92); backdrop-filter: blur(12px);
          border-bottom: 1px solid rgba(255, 255, 255, 0.08);
        }
        .ha-header.force-show { display: flex; }
        .ha-header-title { font-size: 17px; font-weight: 600; color: #f0f6fc; }
        .wrap { max-width: 1240px; margin: 0 auto; padding: 24px 20px 56px; }
        .topbar {
          display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
          gap: 16px; padding: 18px 22px; border-radius: 16px;
          background: rgba(22, 27, 34, 0.78); backdrop-filter: blur(14px);
          border: 1px solid rgba(255, 255, 255, 0.08);
          box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
        }
        .brand { display: flex; align-items: center; gap: 14px; }
        .badge-op {
          padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 700;
          letter-spacing: 0.08em; background: var(--accent); color: #0d1117;
        }
        h1 { margin: 0; font-size: 20px; font-weight: 700; color: #f0f6fc; }
        .sub { font-size: 12px; color: #8b949e; margin-top: 2px; }
        .actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
        select, input[type="text"], input[type="password"], input[type="number"] {
          background: #0d1117; color: #e6edf3; border: 1px solid rgba(255, 255, 255, 0.14);
          border-radius: 10px; padding: 8px 12px; font-size: 13px; outline: none;
        }
        button {
          cursor: pointer; border: 1px solid rgba(255, 255, 255, 0.12);
          background: rgba(255, 255, 255, 0.06); color: #f0f6fc;
          padding: 8px 14px; border-radius: 10px; font-size: 13px; font-weight: 600;
          transition: all 0.15s ease;
        }
        button:hover:not(:disabled) { border-color: var(--accent); background: rgba(255, 255, 255, 0.11); }
        button:disabled { opacity: 0.5; cursor: wait; }
        button.primary { background: var(--accent); border-color: var(--accent); color: #0d1117; }
        button.danger { background: rgba(239, 68, 68, 0.16); border-color: rgba(239, 68, 68, 0.45); color: #fca5a5; }
        .tabs { display: flex; gap: 8px; margin: 20px 0; flex-wrap: wrap; }
        .tab.active { background: var(--accent); border-color: var(--accent); color: #0d1117; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; }
        .card {
          background: rgba(22, 27, 34, 0.75); backdrop-filter: blur(12px);
          border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 16px; padding: 18px 20px;
        }
        .kpi-label { font-size: 12px; color: #8b949e; text-transform: uppercase; letter-spacing: 0.05em; }
        .kpi-val { font-size: 26px; font-weight: 700; margin-top: 6px; color: #f0f6fc; }
        .kpi-meta { font-size: 12px; color: #8b949e; margin-top: 6px; }
        .pill-ok { color: #34d399; font-weight: 600; }
        .pill-ko { color: #f87171; font-weight: 600; }
        .table-wrap { width: 100%; overflow-x: auto; }
        table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
        th, td { text-align: left; padding: 10px 8px; border-bottom: 1px solid rgba(255, 255, 255, 0.06); }
        th { color: #8b949e; font-weight: 600; font-size: 11px; text-transform: uppercase; }
        code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #93c5fd; }
        .menu-btn {
          display: inline-flex; align-items: center; justify-content: center;
          width: 40px; height: 40px; padding: 0; font-size: 20px; border-radius: 10px;
          background: transparent; border: 1px solid transparent; color: #f0f6fc;
        }
        .toast {
          position: fixed; bottom: 24px; right: 24px; z-index: 50;
          background: #161b22; border: 1px solid var(--accent); color: #f0f6fc;
          padding: 12px 18px; border-radius: 12px; box-shadow: 0 10px 28px rgba(0, 0, 0, 0.5);
        }
        @media (max-width: 870px) { .ha-header { display: flex; } }
      </style>

      <div class="ha-header ${this._narrow ? "force-show" : ""}">
        <button class="menu-btn" id="btn-ha-menu" aria-label="Menu">☰</button>
        <div class="ha-header-title">Zigbee Universal Migrator</div>
      </div>

      <div class="wrap">
        <div class="topbar">
          <div class="brand">
            ${_renderLogoSvg()}
            <div>
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <h1>Zigbee Universal Migrator</h1>
                <span class="badge-op">DOMOLINK SUITE</span>
              </div>
              <div class="sub">Migration ZHA ↔ Z2M ↔ deCONZ • Hubs Propriétaires • Générateur Quirks v2</div>
            </div>
          </div>
          <div class="actions">
            <button id="btn-refresh" ${this._busy ? "disabled" : ""}>Actualiser l'audit</button>
          </div>
        </div>

        <div class="tabs">
          ${tabs.map(([id, label]) => `
            <button class="tab ${this._activeTab === id ? "active" : ""}" data-tab="${id}">${label}</button>
          `).join("")}
        </div>

        ${body}
      </div>

      ${this._toast ? `<div class="toast">${_escapeHtml(this._toast)}</div>` : ""}
    `;

    this._bindEvents();
  }

  _bindEvents() {
    const r = this.shadowRoot;
    if (!r) return;

    r.getElementById("btn-ha-menu")?.addEventListener("click", () => {
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    });
    r.getElementById("btn-refresh")?.addEventListener("click", () => this._loadAudit());

    r.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._activeTab = btn.getAttribute("data-tab") || "audit";
        this._render();
      });
    });

    r.querySelectorAll(".btn-rollback").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.getAttribute("data-path");
        if (p) this._rollback(p);
      });
    });

    r.getElementById("btn-pc-download")?.addEventListener("click", () => this._downloadPcBackup());
    r.getElementById("btn-pc-restore")?.addEventListener("click", () => {
      const inp = r.getElementById("inp-pc-restore");
      const file = inp?.files?.[0];
      this._restorePcBackup(file);
    });
    r.getElementById("chk-auto-pc-backup")?.addEventListener("change", (e) => {
      this._autoDownloadBackup = Boolean(e.target.checked);
    });

    r.getElementById("sel-src")?.addEventListener("change", (e) => { this._srcStack = e.target.value; });
    r.getElementById("sel-tgt")?.addEventListener("change", (e) => { this._tgtStack = e.target.value; });
    r.getElementById("inp-margin")?.addEventListener("change", (e) => { this._margin = e.target.value; });
    r.getElementById("inp-ext")?.addEventListener("change", (e) => { this._extArchivePath = e.target.value; });
    r.getElementById("btn-diff")?.addEventListener("click", () => this._runDiff());
    r.getElementById("btn-migrate")?.addEventListener("click", () => this._runMigration());

    r.getElementById("inp-bpath")?.addEventListener("change", (e) => { this._bundlePath = e.target.value; });
    r.getElementById("inp-bpass")?.addEventListener("change", (e) => { this._bundlePassword = e.target.value; });
    r.getElementById("btn-export")?.addEventListener("click", () => this._runExport());
    r.getElementById("btn-import")?.addEventListener("click", () => this._runImport());

    r.getElementById("btn-pair-start")?.addEventListener("click", () => this._startPairing());
    r.getElementById("btn-pair-stop")?.addEventListener("click", () => this._stopPairing());
    r.querySelectorAll(".btn-confirm-pair").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._confirmPairing(btn.getAttribute("data-src"), btn.getAttribute("data-tgt"));
      });
    });

    r.getElementById("inp-sniff-ieee")?.addEventListener("change", (e) => { this._snifferIeee = e.target.value; });
    r.getElementById("btn-sniff")?.addEventListener("click", () => this._startSniffer());
    r.getElementById("btn-gen-quirk")?.addEventListener("click", () => this._generateQuirkFromSniffer());
  }
}

if (!customElements.get("zigbee-migrator-panel")) {
  customElements.define("zigbee-migrator-panel", ZigbeeMigratorPanel);
}
