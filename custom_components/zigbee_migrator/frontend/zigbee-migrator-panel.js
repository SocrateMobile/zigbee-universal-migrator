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
    this._netCoordUrl = "";
    this._netCoordLabel = "";
    this._sourceChip = "unknown";
    this._targetChip = "unknown";
    this._settings = null;

    // Guided Mode (Wizard) state
    this._wizardOpen = false;
    this._wizardStep = 1;
    this._wizardBackupDone = false;
    this._wizardSnapshotPath = null;
    this._wizardSource = null;
    this._wizardSourceKind = null; // "radio" | "external_box" | "proprietary"
    this._wizardTarget = null;
    this._wizardConversionResult = null;
    this._wizardMigrationReport = null;
    this._wizardRestarting = false;
    this._wizardScope = "all"; // "all" | "partial"
    this._wizardSourceDevices = [];
    this._wizardDevicesError = null;
    this._wizardSelectedIds = new Set();
    this._wizardSearch = "";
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
      const s = this._audit?.settings;
      if (s && !this._settings) {
        this._srcStack = s.source_stack || this._srcStack;
        this._tgtStack = s.target_stack || this._tgtStack;
        this._margin = s.frame_counter_margin ?? this._margin;
        this._autoQuirks = s.auto_generate_quirks ?? this._autoQuirks;
        this._autoDownloadBackup = s.auto_backup_before_migrate ?? this._autoDownloadBackup;
      }
      if (s) {
        this._settings = { ...s };
      }
      const coords = this._audit?.coordinators || [];
      if (coords.length && this._sourceChip === "unknown") {
        this._sourceChip = coords[0].chip_family || "unknown";
        this._targetChip = coords[coords.length - 1].chip_family || this._sourceChip;
      }
    } catch (err) {
      this._showToast(`Erreur audit : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _probeNetworkCoordinator() {
    const url = (this._netCoordUrl || "").trim();
    if (!url) {
      this._showToast("Entrez une URL socket://IP:PORT (ex: socket://192.168.1.50:6638).");
      return;
    }
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/coordinator/probe", {
        url,
        ...(this._netCoordLabel ? { label: this._netCoordLabel } : {}),
        save: true,
      });
      const label = res.coordinator?.model || url;
      this._showToast(
        res.reachable
          ? `Coordinateur réseau joignable et enregistré : ${label}`
          : `Coordinateur enregistré (${label}), mais port TCP non joignable actuellement.`
      );
      this._netCoordUrl = "";
      this._netCoordLabel = "";
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur test réseau : ${err?.message || err}`);
      this._busy = false;
      this._render();
    }
  }

  async _applyCoordinatorPort(targetStack, port, adapter, baudrate) {
    if (!confirm(`Appliquer le coordinateur "${port}" à ${targetStack.toUpperCase()} ? Un snapshot de sécurité sera créé.`)) {
      return;
    }
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/coordinator/apply", {
        target_stack: targetStack,
        port,
        ...(adapter && adapter !== "unknown" ? { adapter } : {}),
        ...(baudrate ? { baudrate: Number(baudrate) } : {}),
      });
      this._showToast(
        res.updated
          ? `Port mis à jour pour ${targetStack.toUpperCase()} (${port}). Redémarrez Home Assistant / Z2M.`
          : `Aucune configuration ${targetStack.toUpperCase()} trouvée à mettre à jour.`
      );
    } catch (err) {
      this._showToast(`Erreur application port : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _saveSettings() {
    if (!this._settings) return;
    this._busy = true;
    this._render();
    try {
      const res = await this._ws("zigbee_migrator/settings/update", {
        settings: this._settings,
      });
      this._settings = res.settings || this._settings;
      this._srcStack = this._settings.source_stack || this._srcStack;
      this._tgtStack = this._settings.target_stack || this._tgtStack;
      this._margin = this._settings.frame_counter_margin ?? this._margin;
      this._autoQuirks = this._settings.auto_generate_quirks ?? this._autoQuirks;
      this._autoDownloadBackup = this._settings.auto_backup_before_migrate ?? this._autoDownloadBackup;
      this._showToast("Réglages enregistrés avec succès.");
      await this._loadAudit();
    } catch (err) {
      this._showToast(`Erreur sauvegarde réglages : ${err?.message || err}`);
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
        source_chip: this._sourceChip || "unknown",
        target_chip: this._targetChip || "unknown",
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
        <h3 style="margin:0 0 8px;">Matériel & Coordinateurs USB / RJ45 / Wi-Fi</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Modèle & Fabricant</th><th>Transport</th><th>Chemin / URL</th><th>Puce / Adaptateur</th><th>Spoofing IEEE</th><th>Actions</th></tr></thead>
            <tbody>
              ${coords.length ? coords.map((c) => {
                const transportLabel =
                  c.transport === "usb_ethernet_wifi" ? "USB / RJ45 / Wi-Fi" :
                  c.transport === "ethernet_wifi" ? "RJ45 / Wi-Fi" :
                  c.transport === "wifi" ? "Wi-Fi" :
                  c.transport === "gpio_uart" ? "GPIO UART" : "USB";
                const reachHtml = c.is_network
                  ? (c.reachable === true
                      ? ' <span class="pill-ok">En ligne</span>'
                      : (c.reachable === false ? ' <span class="pill-ko">Hors ligne</span>' : ""))
                  : "";
                return `
                <tr>
                  <td>
                    <strong>${_escapeHtml(c.model || c.name)}</strong>
                    <div class="sub">${_escapeHtml(c.manufacturer || "Inconnu")}${c.vid_pid ? ` • VID:PID <code>${_escapeHtml(c.vid_pid)}</code>` : ""}</div>
                  </td>
                  <td><span class="pill-ok">${_escapeHtml(transportLabel)}</span>${reachHtml}</td>
                  <td><code>${_escapeHtml(c.path)}</code></td>
                  <td>
                    <code>${_escapeHtml(c.chip_family)}</code>
                    <div class="sub">${_escapeHtml(c.adapter || "—")} • ${_escapeHtml(c.baudrate || 115200)} bps</div>
                  </td>
                  <td>${c.supports_ieee_write ? '<span class="pill-ok">Supporté</span>' : '<span class="sub">Non requis / EEPROM</span>'}</td>
                  <td>
                    <div style="display:flex;gap:6px;flex-wrap:wrap;">
                      <button class="btn-apply-port" data-stack="zha" data-port="${_escapeHtml(c.path)}" data-adapter="${_escapeHtml(c.adapter || "")}" data-baud="${_escapeHtml(c.baudrate || 115200)}" ${this._busy ? "disabled" : ""}>→ ZHA</button>
                      <button class="btn-apply-port" data-stack="zigbee2mqtt" data-port="${_escapeHtml(c.path)}" data-adapter="${_escapeHtml(c.adapter || "")}" data-baud="${_escapeHtml(c.baudrate || 115200)}" ${this._busy ? "disabled" : ""}>→ Z2M</button>
                    </div>
                  </td>
                </tr>`;
              }).join("") : '<tr><td colspan="6" class="sub">Aucun coordinateur détecté localement. Ajoutez un coordinateur réseau ci-dessous.</td></tr>'}
            </tbody>
          </table>
        </div>

        <div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.08);">
          <div class="kpi-label" style="margin-bottom:6px;">Ajouter / Tester un coordinateur RJ45 PoE ou Wi-Fi (SLZB-06, UZG-01, TubeZB, ZBBridge, ZiGate WiFi)</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <input id="inp-net-coord-url" type="text" placeholder="socket://192.168.1.50:6638" value="${_escapeHtml(this._netCoordUrl)}" style="min-width:240px;flex:1;" />
            <input id="inp-net-coord-label" type="text" placeholder="Nom personnalisé (ex: SLZB-06 Salon)" value="${_escapeHtml(this._netCoordLabel)}" style="min-width:200px;flex:1;" />
            <button id="btn-probe-net-coord" class="primary" ${this._busy ? "disabled" : ""}>Tester & Enregistrer</button>
          </div>
        </div>

        ${(a.signature_catalog || []).length ? `
          <details style="margin-top:12px;">
            <summary style="cursor:pointer;font-size:12px;color:#8b949e;">Voir le catalogue complet des ${(a.signature_catalog || []).length} signatures matérielles reconnues (USB & RJ45/Wi-Fi)</summary>
            <div class="table-wrap" style="margin-top:8px;max-height:260px;overflow:auto;">
              <table>
                <thead><tr><th>Fabricant</th><th>Modèle</th><th>Transport</th><th>Puce / Adaptateur</th><th>Port / Baudrate</th></tr></thead>
                <tbody>
                  ${(a.signature_catalog || []).map((s) => `
                    <tr>
                      <td>${_escapeHtml(s.manufacturer)}</td>
                      <td><strong>${_escapeHtml(s.model)}</strong></td>
                      <td><code>${_escapeHtml(s.transport)}</code></td>
                      <td><code>${_escapeHtml(s.chip_family)}</code> (${_escapeHtml(s.adapter)})</td>
                      <td>${s.default_port ? `TCP ${s.default_port}` : "USB/UART"} • ${s.default_baudrate} bps</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </details>
        ` : ""}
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
          <div>
            <div class="kpi-label">Puce Source (Analyse IEEE)</div>
            <select id="sel-src-chip" style="width:100%;margin-top:6px;">
              ${["unknown", "ti_znp", "silabs_ezsp", "deconz_conbee", "zigate"].map((ch) => `<option value="${ch}" ${this._sourceChip === ch ? "selected" : ""}>${ch}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Puce Cible (Analyse IEEE)</div>
            <select id="sel-tgt-chip" style="width:100%;margin-top:6px;">
              ${["unknown", "ti_znp", "silabs_ezsp", "deconz_conbee", "zigate"].map((ch) => `<option value="${ch}" ${this._targetChip === ch ? "selected" : ""}>${ch}</option>`).join("")}
            </select>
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

  _renderSettingsTab() {
    const s = this._settings || {};
    const coords = this._audit?.coordinators || [];
    const stackOpts = ["zha", "zigbee2mqtt", "deconz", "zigate", "jeedom_zigbee", "jeedom_z2m", "domoticz", "iobroker"];
    const tgtOpts = ["zha", "zigbee2mqtt", "deconz"];
    const baudOpts = [38400, 57600, 115200, 230400, 460800, 921600];

    return `
      <div class="card">
        <h3 style="margin:0 0 12px;">Réglages avancés de l'intégration & Coordinateurs</h3>
        <div class="grid">
          <div>
            <div class="kpi-label">Pile Source par défaut</div>
            <select id="set-src-stack" style="width:100%;margin-top:6px;">
              ${stackOpts.map((st) => `<option value="${st}" ${s.source_stack === st ? "selected" : ""}>${st}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Pile Cible par défaut</div>
            <select id="set-tgt-stack" style="width:100%;margin-top:6px;">
              ${tgtOpts.map((st) => `<option value="${st}" ${s.target_stack === st ? "selected" : ""}>${st}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Coordinateur actif</div>
            <select id="set-coord-port" style="width:100%;margin-top:6px;">
              <option value="auto" ${(s.coordinator_port || "auto") === "auto" ? "selected" : ""}>Auto-détection / Manuel</option>
              ${coords.map((c) => `<option value="${_escapeHtml(c.path)}" ${s.coordinator_port === c.path ? "selected" : ""}>${_escapeHtml(c.manufacturer)} — ${_escapeHtml(c.model)} (${_escapeHtml(c.path)})</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Vitesse série (Baudrate)</div>
            <select id="set-baudrate" style="width:100%;margin-top:6px;">
              ${baudOpts.map((b) => `<option value="${b}" ${Number(s.baudrate || 115200) === b ? "selected" : ""}>${b} bps</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="kpi-label">Marge Frame Counter (anti-rejeu)</div>
            <input id="set-margin" type="number" min="500" max="50000" value="${_escapeHtml(s.frame_counter_margin ?? 2500)}" style="width:100%;margin-top:6px;" />
          </div>
          <div>
            <div class="kpi-label">Suffixe des entités archivées</div>
            <input id="set-legacy-suffix" type="text" value="${_escapeHtml(s.legacy_suffix ?? "_legacy")}" style="width:100%;margin-top:6px;" />
          </div>
        </div>

        <div style="margin-top:14px;">
          <div class="kpi-label">Coordinateurs RJ45 / Wi-Fi enregistrés (socket://ip:port séparés par des virgules)</div>
          <input id="set-net-coords" type="text" placeholder="socket://192.168.1.50:6638, socket://192.168.1.51:6638" value="${_escapeHtml(s.network_coordinators || "")}" style="width:100%;margin-top:6px;" />
        </div>

        <div style="display:flex;flex-direction:column;gap:8px;margin-top:14px;font-size:13px;">
          <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;">
            <input id="set-auto-quirks" type="checkbox" ${s.auto_generate_quirks !== false ? "checked" : ""} />
            Générer automatiquement les Quirks ZHA v2 / Converters Z2M lors des migrations
          </label>
          <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;">
            <input id="set-auto-backup" type="checkbox" ${s.auto_backup_before_migrate !== false ? "checked" : ""} />
            Télécharger / créer automatiquement une sauvegarde avant chaque migration
          </label>
          <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;">
            <input id="set-auto-port" type="checkbox" ${s.auto_update_coordinator_port ? "checked" : ""} />
            Mettre à jour automatiquement le port série/réseau de la pile cible
          </label>
          <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;">
            <input id="set-keep-legacy" type="checkbox" ${s.keep_legacy_entities !== false ? "checked" : ""} />
            Conserver les anciennes entités (renommer avec suffixe et désactiver au lieu de supprimer)
          </label>
        </div>

        <div style="margin-top:16px;">
          <button id="btn-save-settings" class="primary" ${this._busy ? "disabled" : ""}>Enregistrer les réglages</button>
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
      ["settings", "Réglages"],
    ];

    let body = "";
    if (this._wizardOpen) {
      body = this._renderWizard();
    } else {
      if (this._activeTab === "audit") body = this._renderAuditTab();
      else if (this._activeTab === "migrate") body = this._renderMigrateTab();
      else if (this._activeTab === "bundle") body = this._renderBundleTab();
      else if (this._activeTab === "pairing") body = this._renderPairingTab();
      else if (this._activeTab === "quirks") body = this._renderQuirksTab();
      else if (this._activeTab === "settings") body = this._renderSettingsTab();
    }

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
        .wizard-stepper {
          display: flex; gap: 8px; flex-wrap: wrap; margin: 18px 0;
        }
        .w-step {
          display: inline-flex; align-items: center; gap: 8px; padding: 8px 12px;
          border-radius: 10px; font-size: 12px; font-weight: 600;
          background: rgba(22, 27, 34, 0.75); border: 1px solid rgba(255, 255, 255, 0.08);
          color: #8b949e;
        }
        .w-step.active { border-color: var(--accent); color: #f0f6fc; background: rgba(56, 189, 248, 0.14); }
        .w-step.done { border-color: rgba(52, 211, 153, 0.45); color: #34d399; }
        .w-num {
          display: inline-flex; align-items: center; justify-content: center;
          width: 20px; height: 20px; border-radius: 999px; font-size: 11px;
          background: rgba(255, 255, 255, 0.08);
        }
        .w-step.active .w-num { background: var(--accent); color: #0d1117; }
        .w-step.done .w-num { background: #34d399; color: #0d1117; }
        .w-choice-card {
          display: flex; flex-direction: column; align-items: flex-start; gap: 4px;
          text-align: left; padding: 14px 16px; border-radius: 12px;
          background: rgba(22, 27, 34, 0.8); border: 1px solid rgba(255, 255, 255, 0.1);
        }
        .w-choice-card.selected { border-color: var(--accent); background: rgba(56, 189, 248, 0.12); }
        .device-badges { display: flex; flex-wrap: wrap; gap: 8px; max-height: 320px; overflow-y: auto; }
        .device-badge {
          display: inline-flex; align-items: center; gap: 8px; text-align: left;
          padding: 7px 12px; border-radius: 999px; font-size: 12px;
          background: rgba(255, 255, 255, 0.04); border: 1px solid rgba(255, 255, 255, 0.14);
          color: #e6edf3;
        }
        .device-badge.selected {
          border-color: var(--accent); background: rgba(56, 189, 248, 0.18); color: #f0f6fc;
        }
        .badge-check {
          display: inline-flex; align-items: center; justify-content: center;
          width: 18px; height: 18px; border-radius: 999px; font-size: 11px; font-weight: 700;
          background: rgba(255, 255, 255, 0.1);
        }
        .device-badge.selected .badge-check { background: var(--accent); color: #0d1117; }
        .status-dot {
          width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; display: inline-block;
        }
        .status-dot.online { background: #34d399; box-shadow: 0 0 6px rgba(52, 211, 153, 0.75); }
        .status-dot.offline { background: #f87171; box-shadow: 0 0 6px rgba(248, 113, 113, 0.65); }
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
            <button id="btn-toggle-wizard" class="primary">
              ${this._wizardOpen ? "Quitter le Mode Guidé" : "Mode Guidé (6 étapes)"}
            </button>
            <button id="btn-refresh" ${this._busy ? "disabled" : ""}>Actualiser l'audit</button>
          </div>
        </div>

        ${this._wizardOpen ? "" : `
          <div class="tabs">
            ${tabs.map(([id, label]) => `
              <button class="tab ${this._activeTab === id ? "active" : ""}" data-tab="${id}">${label}</button>
            `).join("")}
          </div>
        `}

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
    r.getElementById("btn-toggle-wizard")?.addEventListener("click", () => {
      this._wizardOpen = !this._wizardOpen;
      if (this._wizardOpen && !this._wizardStep) this._wizardStep = 1;
      this._render();
    });
    r.getElementById("btn-refresh")?.addEventListener("click", () => this._loadAudit());
    if (this._wizardOpen) {
      this._bindWizardEvents();
    }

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
    r.getElementById("sel-src-chip")?.addEventListener("change", (e) => { this._sourceChip = e.target.value; });
    r.getElementById("sel-tgt-chip")?.addEventListener("change", (e) => { this._targetChip = e.target.value; });
    r.getElementById("inp-margin")?.addEventListener("change", (e) => { this._margin = e.target.value; });
    r.getElementById("inp-ext")?.addEventListener("change", (e) => { this._extArchivePath = e.target.value; });
    r.getElementById("btn-diff")?.addEventListener("click", () => this._runDiff());
    r.getElementById("btn-migrate")?.addEventListener("click", () => this._runMigration());

    r.getElementById("inp-net-coord-url")?.addEventListener("input", (e) => { this._netCoordUrl = e.target.value; });
    r.getElementById("inp-net-coord-label")?.addEventListener("input", (e) => { this._netCoordLabel = e.target.value; });
    r.getElementById("btn-probe-net-coord")?.addEventListener("click", () => this._probeNetworkCoordinator());
    r.querySelectorAll(".btn-apply-port").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._applyCoordinatorPort(
          btn.getAttribute("data-stack"),
          btn.getAttribute("data-port"),
          btn.getAttribute("data-adapter"),
          btn.getAttribute("data-baud")
        );
      });
    });

    if (this._settings) {
      r.getElementById("set-src-stack")?.addEventListener("change", (e) => { this._settings.source_stack = e.target.value; });
      r.getElementById("set-tgt-stack")?.addEventListener("change", (e) => { this._settings.target_stack = e.target.value; });
      r.getElementById("set-coord-port")?.addEventListener("change", (e) => { this._settings.coordinator_port = e.target.value; });
      r.getElementById("set-baudrate")?.addEventListener("change", (e) => { this._settings.baudrate = Number(e.target.value); });
      r.getElementById("set-margin")?.addEventListener("change", (e) => { this._settings.frame_counter_margin = Number(e.target.value); });
      r.getElementById("set-legacy-suffix")?.addEventListener("change", (e) => { this._settings.legacy_suffix = e.target.value; });
      r.getElementById("set-net-coords")?.addEventListener("change", (e) => { this._settings.network_coordinators = e.target.value; });
      r.getElementById("set-auto-quirks")?.addEventListener("change", (e) => { this._settings.auto_generate_quirks = Boolean(e.target.checked); });
      r.getElementById("set-auto-backup")?.addEventListener("change", (e) => { this._settings.auto_backup_before_migrate = Boolean(e.target.checked); });
      r.getElementById("set-auto-port")?.addEventListener("change", (e) => { this._settings.auto_update_coordinator_port = Boolean(e.target.checked); });
      r.getElementById("set-keep-legacy")?.addEventListener("change", (e) => { this._settings.keep_legacy_entities = Boolean(e.target.checked); });
      r.getElementById("btn-save-settings")?.addEventListener("click", () => this._saveSettings());
    }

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

  async _wizardRunBackup() {
    this._busy = true;
    this._render();
    try {
      const snap = await this._ws("zigbee_migrator/wizard/snapshot");
      this._wizardSnapshotPath = snap.snapshot_path;
      const zipOk = await this._downloadPcBackup();
      if (!zipOk) {
        this._showToast("Le téléchargement .zip sur PC/Mac a échoué.");
        return;
      }
      this._wizardBackupDone = true;
      this._wizardStep = 2;
      this._showToast("Sauvegarde serveur + PC/Mac terminée !");
    } catch (err) {
      this._showToast(`Erreur sauvegarde : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _wizardSelectSource(src, kind) {
    this._wizardSource = src;
    this._wizardSourceKind = kind;
    this._wizardTarget = null;
    this._diff = null;
    this._wizardScope = "all";
    this._wizardSourceDevices = [];
    this._wizardDevicesError = null;
    this._wizardSelectedIds = new Set();
    this._wizardSearch = "";
    this._wizardConversionResult = null;
    this._wizardMigrationReport = null;
    this._wizardStep = 3;
    this._render();
  }

  async _wizardLoadSourceDevices() {
    this._wizardDevicesError = null;
    try {
      const res = await this._ws("zigbee_migrator/wizard/source_devices", {
        source_stack: this._wizardSource,
        ...(this._extArchivePath ? { external_archive_path: this._extArchivePath } : {}),
      });
      this._wizardSourceDevices = res.devices || [];
    } catch (err) {
      this._wizardDevicesError = err?.message || String(err);
      this._showToast(`Chargement des appareils : ${this._wizardDevicesError}`);
      this._wizardSourceDevices = [];
    }
  }

  _wizardMatchesSearch(dev, q) {
    if (!q) return true;
    const hay = [
      dev.custom_name,
      dev.original_name,
      dev.internal_id,
      dev.ieee_address,
      dev.manufacturer,
      dev.model,
      dev.area_name,
      ...(dev.entities || []).flatMap((e) => [e.old_entity_id, e.unique_id]),
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  }

  _wizardFilteredDevices() {
    const q = (this._wizardSearch || "").trim().toLowerCase();
    return this._wizardSourceDevices.filter((d) => this._wizardMatchesSearch(d, q));
  }

  _wizardSelectedPayload() {
    if (this._wizardScope !== "partial") return {};
    return { selected_device_ids: Array.from(this._wizardSelectedIds) };
  }

  async _wizardSelectTarget(tgt) {
    if (tgt === this._wizardSource) {
      this._showToast("La destination doit être différente de la source.");
      return;
    }
    this._wizardTarget = tgt;
    this._diff = null;
    this._busy = true;
    this._render();
    try {
      await this._wizardLoadSourceDevices();
      if (this._wizardSourceKind === "radio") {
        this._diff = await this._ws("zigbee_migrator/diff", {
          source_stack: this._wizardSource,
          target_stack: this._wizardTarget,
        });
      }
    } catch (err) {
      this._showToast(`Pré-contrôle : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _wizardRunConversions() {
    if (this._wizardScope === "partial" && this._wizardSelectedIds.size === 0) {
      this._showToast("Sélectionnez au moins un appareil à migrer.");
      return;
    }
    this._wizardStep = 4;
    this._wizardConversionResult = null;
    this._busy = true;
    this._render();
    try {
      this._wizardConversionResult = await this._ws("zigbee_migrator/wizard/prepare_conversions", {
        source_stack: this._wizardSource,
        target_stack: this._wizardTarget,
        ...(this._extArchivePath ? { external_archive_path: this._extArchivePath } : {}),
        ...this._wizardSelectedPayload(),
      });
      this._showToast("Analyse et conversion des Quirks/Converters terminées.");
    } catch (err) {
      this._showToast(`Erreur conversion : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _wizardRunMigration() {
    this._wizardStep = 5;
    this._wizardMigrationReport = null;
    this._busy = true;
    this._render();
    try {
      if (this._wizardSourceKind === "proprietary") {
        this._pairingState = await this._ws("zigbee_migrator/pairing/start", {
          target_stack: this._wizardTarget,
          domains: [this._wizardSource],
          ...this._wizardSelectedPayload(),
        });
        this._pairingCandidates = [];
        this._showToast("Session de ré-appairage guidé démarrée.");
      } else {
        this._wizardMigrationReport = await this._ws("zigbee_migrator/migrate", {
          source_stack: this._wizardSource,
          target_stack: this._wizardTarget,
          frame_counter_margin: Number(this._margin) || 2500,
          auto_generate_quirks: false,
          remap_entities: true,
          ...(this._extArchivePath ? { external_archive_path: this._extArchivePath } : {}),
          ...this._wizardSelectedPayload(),
        });
        if (this._wizardMigrationReport?.success) {
          this._showToast("Migration exécutée avec succès !");
        } else {
          this._showToast("Migration échouée : rollback atomique effectué.");
        }
      }
    } catch (err) {
      this._showToast(`Erreur migration : ${err?.message || err}`);
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _wizardRestartHa() {
    if (!confirm("Redémarrer Home Assistant maintenant pour finaliser la migration ?")) {
      return;
    }
    this._wizardRestarting = true;
    this._render();
    try {
      await this._ws("zigbee_migrator/system/restart");
      this._showToast("Redémarrage de Home Assistant en cours...");
    } catch (_err) {
      this._showToast("Home Assistant redémarre, reconnectez-vous dans quelques instants.");
    }
  }

  _renderWizard() {
    const steps = [
      [1, "Sauvegarde"],
      [2, "Source"],
      [3, "Destination"],
      [4, "Quirks"],
      [5, "Migration"],
      [6, "Relance HA"],
    ];

    const stepperHtml = `
      <div class="wizard-stepper">
        ${steps.map(([num, label]) => {
          const done = num < this._wizardStep || (num === 1 && this._wizardBackupDone);
          const active = num === this._wizardStep;
          return `
            <div class="w-step ${active ? "active" : ""} ${done ? "done" : ""}">
              <span class="w-num">${done && !active ? "✓" : num}</span>
              <span>${label}</span>
            </div>
          `;
        }).join("")}
      </div>
    `;

    let content = "";

    if (this._wizardStep === 1) {
      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 1/6 — Sauvegarde complète avant migration</h2>
          <div class="sub" style="margin-bottom:16px;">
            Avant toute modification, nous allons créer un snapshot de sécurité sur le serveur Home Assistant <strong>et</strong> télécharger une archive <code>.zip</code> complète sur votre PC / Mac (ZHA, Zigbee2MQTT, deCONZ, ZiGate, Quirks et registres HA).
          </div>
          <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;">
            <button id="w-btn-backup" class="primary" ${this._busy ? "disabled" : ""}>
              Lancer la sauvegarde complète (Serveur + PC/Mac)
            </button>
            ${this._wizardBackupDone ? `<button id="w-btn-next-1">Continuer →</button>` : ""}
            <button id="w-btn-skip-1" style="opacity:0.75;">Passer (j'ai déjà une sauvegarde)</button>
          </div>
          ${this._wizardSnapshotPath ? `<div class="pill-ok" style="margin-top:12px;">Snapshot créé : <code>${_escapeHtml(this._wizardSnapshotPath)}</code></div>` : ""}
        </div>
      `;
    } else if (this._wizardStep === 2) {
      const stacks = this._audit?.available_stacks || {};
      const propDomains = this._audit?.proprietary_domains || {};
      const radioLabels = {
        zha: "ZHA (Zigbee Home Automation)",
        zigbee2mqtt: "Zigbee2MQTT",
        deconz: "deCONZ / ConBee",
        zigate: "ZiGate",
      };
      const extBoxes = [
        ["jeedom_zigbee", "Jeedom (Zigbee / zigpy)"],
        ["jeedom_z2m", "Jeedom (JeeZigbee / Z2M)"],
        ["domoticz", "Domoticz (Zigbee4Domoticz)"],
        ["iobroker", "ioBroker.zigbee"],
      ];
      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 2/6 — Sélectionnez l'intégration source</h2>
          <div class="sub" style="margin-bottom:14px;">Choisissez la pile Zigbee ou la passerelle propriétaire à migrer.</div>

          <div class="kpi-label" style="margin-bottom:8px;">Piles Zigbee Universelles détectées</div>
          <div class="grid" style="margin-bottom:16px;">
            ${Object.entries(radioLabels).map(([id, label]) => `
              <button class="w-choice-card ${this._wizardSource === id ? "selected" : ""}" data-wsrc="${id}" data-wkind="radio" ${!stacks[id] ? 'style="opacity:0.55;"' : ""}>
                <strong>${label}</strong>
                <div class="sub">${stacks[id] ? '<span class="pill-ok">Détectée sur HA</span>' : "Non détectée"}</div>
              </button>
            `).join("")}
          </div>

          <div class="kpi-label" style="margin-bottom:8px;">Passerelles Propriétaires détectées</div>
          <div class="grid" style="margin-bottom:16px;">
            ${Object.keys(propDomains).length ? Object.entries(propDomains).map(([dom, count]) => `
              <button class="w-choice-card ${this._wizardSource === dom ? "selected" : ""}" data-wsrc="${_escapeHtml(dom)}" data-wkind="proprietary">
                <strong>${_escapeHtml(dom.toUpperCase())}</strong>
                <div class="sub">${count} appareil(s) — Ré-appairage guidé</div>
              </button>
            `).join("") : '<div class="sub">Aucune passerelle propriétaire (Hue, Tuya, Aqara, Sonoff…) détectée.</div>'}
          </div>

          <div class="kpi-label" style="margin-bottom:8px;">Boxes Externes (Archive ZIP/JSON)</div>
          <input id="w-inp-ext" type="text" placeholder="/config/backup_jeedom.zip (si applicable)" value="${_escapeHtml(this._extArchivePath)}" style="width:100%;margin-bottom:10px;" />
          <div class="grid">
            ${extBoxes.map(([id, label]) => `
              <button class="w-choice-card ${this._wizardSource === id ? "selected" : ""}" data-wsrc="${id}" data-wkind="external_box">
                <strong>${label}</strong>
                <div class="sub">Import depuis archive</div>
              </button>
            `).join("")}
          </div>
          <div style="margin-top:16px;">
            <button id="w-btn-back-2">← Retour</button>
          </div>
        </div>
      `;
    } else if (this._wizardStep === 3) {
      const targets = [
        ["zha", "ZHA (Zigbee Home Automation)", "Intégration native Home Assistant"],
        ["zigbee2mqtt", "Zigbee2MQTT", "Add-on / MQTT + modernExtend"],
        ["deconz", "deCONZ / Dresden", "Phoscon / zll.db"],
      ];
      const canProceedStep3 =
        Boolean(this._wizardTarget) &&
        !this._busy &&
        (this._wizardScope === "all" || this._wizardSelectedIds.size > 0);

      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 3/6 — Sélectionnez l'intégration de destination</h2>
          <div class="sub" style="margin-bottom:14px;">Source choisie : <code>${_escapeHtml(this._wizardSource)}</code></div>
          <div class="grid">
            ${targets.map(([id, label, desc]) => {
              const disabled = id === this._wizardSource;
              return `
                <button class="w-choice-card ${this._wizardTarget === id ? "selected" : ""}" data-wtgt="${id}" ${disabled ? "disabled" : ""}>
                  <strong>${label}</strong>
                  <div class="sub">${disabled ? "Identique à la source" : desc}</div>
                </button>
              `;
            }).join("")}
          </div>
          ${this._diff ? `
            <div style="margin-top:14px;padding:12px;border-radius:10px;background:rgba(56,189,248,0.08);border:1px solid rgba(56,189,248,0.28);">
              <strong>Pré-contrôle :</strong> ${(this._diff.devices || []).length} appareil(s) trouvé(s) • PAN ID <code>${_escapeHtml(this._diff.network?.pan_id)}</code> • Canal <code>${_escapeHtml(this._diff.network?.channel)}</code>
              ${(this._diff.hardware_compatibility?.warnings || []).map((w) => `<div style="margin-top:6px;color:#fbbf24;font-size:12px;">⚠ ${_escapeHtml(w)}</div>`).join("")}
            </div>
          ` : ""}

          ${this._wizardTarget ? `
            <div style="margin-top:18px;padding-top:16px;border-top:1px solid rgba(255,255,255,0.08);">
              <div class="kpi-label" style="margin-bottom:8px;">Périmètre de migration (${this._wizardSourceDevices.length} appareil(s) détecté(s))</div>
              <div class="grid" style="margin-bottom:12px;">
                <button class="w-choice-card ${this._wizardScope === "all" ? "selected" : ""}" data-wscope="all">
                  <strong>Tout migrer</strong>
                  <div class="sub">Migrer l'ensemble des ${this._wizardSourceDevices.length} appareil(s)</div>
                </button>
                <button class="w-choice-card ${this._wizardScope === "partial" ? "selected" : ""}" data-wscope="partial">
                  <strong>Sélection partielle</strong>
                  <div class="sub">Choisir précisément un ou plusieurs appareils</div>
                </button>
              </div>

              ${this._wizardScope === "partial" ? `
                <div style="padding:14px;border-radius:12px;background:rgba(13,17,23,0.75);border:1px solid rgba(255,255,255,0.08);">
                  <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px;">
                    <input id="w-inp-search" type="search" placeholder="Rechercher par nom, unique_id, adresse IEEE, modèle, pièce..." value="${_escapeHtml(this._wizardSearch)}" style="flex:1 1 260px;" />
                    <button id="w-btn-sel-all">Tout sélectionner (filtrés)</button>
                    <button id="w-btn-sel-none">Tout désélectionner</button>
                  </div>
                  <div id="w-sel-count" class="sub" style="margin-bottom:10px;"></div>
                  ${this._wizardDevicesError ? `<div class="pill-ko" style="margin-bottom:10px;">Erreur lors du chargement des appareils : ${_escapeHtml(this._wizardDevicesError)}</div>` : ""}
                  <div id="w-badges-wrap" class="device-badges"></div>
                </div>
              ` : ""}
            </div>
          ` : ""}

          <div style="display:flex;gap:10px;margin-top:16px;">
            <button id="w-btn-back-3">← Retour</button>
            <button id="w-btn-next-3" class="primary" ${canProceedStep3 ? "" : "disabled"}>
              Convertir les Quirks & Préparer →
            </button>
          </div>
        </div>
      `;
    } else if (this._wizardStep === 4) {
      const conv = this._wizardConversionResult;
      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 4/6 — Conversion des Quirks & Méthodes</h2>
          <div class="sub" style="margin-bottom:14px;">
            Analyse des appareils de <code>${_escapeHtml(this._wizardSource)}</code> vers <code>${_escapeHtml(this._wizardTarget)}</code>…
          </div>
          ${this._busy && !conv ? `<div class="sub">Génération des Quirks v2 / External Converters en cours…</div>` : ""}
          ${conv ? `
            <div class="grid" style="margin-bottom:14px;">
              <div class="card"><div class="kpi-label">Appareils analysés</div><div class="kpi-val">${conv.devices_analyzed}</div></div>
              <div class="card"><div class="kpi-label">Nativement supportés</div><div class="kpi-val">${conv.native_devices_count}</div></div>
              <div class="card"><div class="kpi-label">Quirks / Converters générés</div><div class="kpi-val">${(conv.generated_files || []).length}</div></div>
            </div>
            ${(conv.generated_files || []).length ? `
              <div style="margin-bottom:12px;">
                <strong>Fichiers générés :</strong>
                <ul style="margin:6px 0 0 18px;font-size:12px;">
                  ${conv.generated_files.map((f) => `<li><code>${_escapeHtml(f)}</code></li>`).join("")}
                </ul>
              </div>
            ` : '<div class="pill-ok" style="margin-bottom:12px;">✓ Tous les appareils sont pris en charge nativement.</div>'}
            ${(conv.warnings || []).map((w) => `<div style="color:#fbbf24;font-size:12px;margin-bottom:6px;">⚠ ${_escapeHtml(w)}</div>`).join("")}
          ` : ""}
          <div style="display:flex;gap:10px;margin-top:16px;">
            <button id="w-btn-back-4" ${this._busy ? "disabled" : ""}>← Retour</button>
            <button id="w-btn-next-4" class="primary" ${!conv || this._busy ? "disabled" : ""}>
              Lancer la Migration →
            </button>
          </div>
        </div>
      `;
    } else if (this._wizardStep === 5) {
      const rep = this._wizardMigrationReport;
      const isProp = this._wizardSourceKind === "proprietary";
      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 5/6 — Exécution de la Migration</h2>
          ${this._progress ? `
            <div style="margin:12px 0;padding:12px;border-radius:10px;background:rgba(56,189,248,0.1);border:1px solid rgba(56,189,248,0.35);">
              <strong>${_escapeHtml(this._progress.stage || "En cours")}</strong> : ${_escapeHtml(this._progress.detail || this._progress.label || "")}
              ${this._progress.percent !== undefined ? ` (${_escapeHtml(this._progress.percent)}%)` : ""}
            </div>
          ` : ""}

          ${isProp ? `
            <div class="sub" style="margin-bottom:12px;">
              Session de ré-appairage guidé active pour <code>${_escapeHtml(this._wizardSource)}</code> → <code>${_escapeHtml(this._wizardTarget)}</code>. Passez vos équipements en mode appairage et associez-les ci-dessous, puis passez à l'étape finale.
            </div>
            ${this._pairingState?.progress ? `<div class="pill-ok" style="margin-bottom:10px;">${_escapeHtml(this._pairingState.progress.label)}</div>` : ""}
            ${this._pairingCandidates.map((c) => `
              <div style="padding:10px;border-bottom:1px solid rgba(255,255,255,0.08);">
                <strong>${_escapeHtml(c.manufacturer)} ${_escapeHtml(c.model)}</strong> (<code>${_escapeHtml(c.ieee_address)}</code>)
                <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
                  ${(c.suggested_matches || []).map((m) => `
                    <button class="btn-confirm-pair primary" data-src="${_escapeHtml(m.source_internal_id)}" data-tgt="${_escapeHtml(c.target_device_id)}">
                      Associer à "${_escapeHtml(m.source_name)}" (${Math.round((m.confidence || 0) * 100)}%)
                    </button>
                  `).join("")}
                </div>
              </div>
            `).join("")}
            <div style="display:flex;gap:10px;margin-top:16px;">
              <button id="w-btn-next-5" class="primary">Terminer et passer à la relance HA →</button>
            </div>
          ` : `
            ${rep ? `
              <div style="margin-top:12px;">
                <div>Statut : ${rep.success ? '<span class="pill-ok">✓ Migration réussie</span>' : '<span class="pill-ko">✗ Échec (Rollback atomique effectué)</span>'}</div>
                <div class="sub" style="margin-top:6px;">Entités remappées : ${(rep.migrated_entities || []).length} • Orphelines : ${(rep.orphaned_entities || []).length}</div>
                ${(rep.errors || []).map((e) => `<div class="pill-ko" style="margin-top:6px;">${_escapeHtml(e)}</div>`).join("")}
              </div>
              <div style="display:flex;gap:10px;margin-top:16px;">
                ${rep.success ? `<button id="w-btn-next-5" class="primary">Continuer vers la relance HA →</button>` : `<button id="w-btn-back-4">← Revenir</button>`}
              </div>
            ` : `<div class="sub">Migration radio et remappage des entités en cours…</div>`}
          `}
        </div>
      `;
    } else if (this._wizardStep === 6) {
      content = `
        <div class="card">
          <h2 style="margin:0 0 8px;">Étape 6/6 — Relance de Home Assistant & Réveil des appareils</h2>
          <div style="margin:14px 0;padding:16px;border-radius:12px;background:rgba(56,189,248,0.09);border:1px solid rgba(56,189,248,0.35);line-height:1.55;">
            <strong style="color:#38bdf8;">Information importante sur le retour de vos appareils :</strong>
            <ul style="margin:8px 0 0 18px;font-size:13px;">
              <li><strong>Appareils sur secteur (routeurs, ampoules, prises) :</strong> ils se reconnectent généralement en quelques secondes à quelques minutes après le redémarrage.</li>
              <li><strong>Capteurs sur batterie (end-devices) :</strong> ils dorment pour économiser leur pile et remontent progressivement lors de leur prochain réveil (parfois 15 min à 2h).</li>
              <li><strong>Comment forcer la main immédiatement :</strong> actionnez physiquement vos <strong>interrupteurs / switches</strong>, ouvrez et refermez vos <strong>portes / fenêtres</strong> (capteurs d'ouverture), passez devant vos <strong>détecteurs de mouvement</strong> ou appuyez brièvement sur le bouton de test/appairage des capteurs.</li>
            </ul>
          </div>
          <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:16px;">
            <button id="w-btn-restart" class="primary" ${this._wizardRestarting ? "disabled" : ""}>
              ${this._wizardRestarting ? "Redémarrage en cours…" : "Redémarrer Home Assistant maintenant"}
            </button>
            <button id="w-btn-finish">Terminer et fermer le mode guidé</button>
          </div>
        </div>
      `;
    }

    return `${stepperHtml}${content}`;
  }

  _bindWizardEvents() {
    const r = this.shadowRoot;
    if (!r) return;

    r.getElementById("w-btn-backup")?.addEventListener("click", () => this._wizardRunBackup());
    r.getElementById("w-btn-next-1")?.addEventListener("click", () => { this._wizardStep = 2; this._render(); });
    r.getElementById("w-btn-skip-1")?.addEventListener("click", () => { this._wizardStep = 2; this._render(); });

    r.getElementById("w-inp-ext")?.addEventListener("change", (e) => { this._extArchivePath = e.target.value; });
    r.querySelectorAll("[data-wsrc]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._wizardSelectSource(btn.getAttribute("data-wsrc"), btn.getAttribute("data-wkind"));
      });
    });
    r.getElementById("w-btn-back-2")?.addEventListener("click", () => { this._wizardStep = 1; this._render(); });

    r.querySelectorAll("[data-wtgt]").forEach((btn) => {
      btn.addEventListener("click", () => this._wizardSelectTarget(btn.getAttribute("data-wtgt")));
    });
    r.querySelectorAll("[data-wscope]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        this._wizardScope = btn.getAttribute("data-wscope") || "all";
        if (this._wizardScope === "partial" && this._wizardSourceDevices.length === 0) {
          this._busy = true;
          this._render();
          await this._wizardLoadSourceDevices();
          this._busy = false;
        }
        this._render();
      });
    });
    if (this._wizardStep === 3 && this._wizardScope === "partial") {
      this._updateWizardDeviceBadges();
      r.getElementById("w-inp-search")?.addEventListener("input", (e) => {
        this._wizardSearch = e.target.value;
        this._updateWizardDeviceBadges();
      });
      r.getElementById("w-btn-sel-all")?.addEventListener("click", () => {
        for (const d of this._wizardFilteredDevices()) {
          this._wizardSelectedIds.add(d.internal_id);
        }
        this._updateWizardDeviceBadges();
        this._syncStep3ProceedButton();
      });
      r.getElementById("w-btn-sel-none")?.addEventListener("click", () => {
        this._wizardSelectedIds.clear();
        this._updateWizardDeviceBadges();
        this._syncStep3ProceedButton();
      });
    }
    r.getElementById("w-btn-back-3")?.addEventListener("click", () => { this._wizardStep = 2; this._render(); });
    r.getElementById("w-btn-next-3")?.addEventListener("click", () => this._wizardRunConversions());

    r.getElementById("w-btn-back-4")?.addEventListener("click", () => { this._wizardStep = 3; this._render(); });
    r.getElementById("w-btn-next-4")?.addEventListener("click", () => this._wizardRunMigration());

    r.getElementById("w-btn-next-5")?.addEventListener("click", async () => {
      if (this._wizardSourceKind === "proprietary") {
        await this._stopPairing();
      }
      this._wizardStep = 6;
      this._render();
    });

    r.getElementById("w-btn-restart")?.addEventListener("click", () => this._wizardRestartHa());
    r.getElementById("w-btn-finish")?.addEventListener("click", () => {
      this._wizardOpen = false;
      this._render();
    });
  }

  _syncStep3ProceedButton() {
    const btn = this.shadowRoot?.getElementById("w-btn-next-3");
    if (!btn) return;
    const canProceed =
      Boolean(this._wizardTarget) &&
      !this._busy &&
      (this._wizardScope === "all" || this._wizardSelectedIds.size > 0);
    btn.disabled = !canProceed;
  }

  _updateWizardDeviceBadges() {
    const r = this.shadowRoot;
    if (!r) return;
    const wrap = r.getElementById("w-badges-wrap");
    const countEl = r.getElementById("w-sel-count");
    if (!wrap || !countEl) return;

    const filtered = this._wizardFilteredDevices();
    countEl.innerHTML = `<span class="pill-ok">${this._wizardSelectedIds.size}</span> / ${this._wizardSourceDevices.length} appareil(s) sélectionné(s) • ${filtered.length} affiché(s)`;

    if (!filtered.length) {
      wrap.innerHTML = '<div class="sub">Aucun appareil ne correspond à cette recherche.</div>';
      return;
    }

    wrap.innerHTML = filtered.map((d) => {
      const selected = this._wizardSelectedIds.has(d.internal_id);
      const label = d.custom_name || d.original_name || d.model || d.internal_id;
      const meta = [d.area_name, d.ieee_address || d.internal_id].filter(Boolean).join(" • ");
      const isOnline = typeof d.is_online === "boolean"
        ? d.is_online
        : (d.entities || []).some((e) => {
            const st = this._hass?.states?.[e.old_entity_id]?.state;
            return st && st !== "unavailable" && st !== "unknown";
          });
      const dotClass = isOnline ? "online" : "offline";
      const dotTitle = isOnline ? "En ligne" : "Hors ligne";
      return `
        <button type="button" class="device-badge ${selected ? "selected" : ""}" data-dev-id="${_escapeHtml(d.internal_id)}">
          <span class="badge-check">${selected ? "✓" : "+"}</span>
          <span class="status-dot ${dotClass}" title="${dotTitle}" aria-label="${dotTitle}"></span>
          <span>
            <strong>${_escapeHtml(label)}</strong>
            <span class="sub" style="display:block;font-size:11px;">${_escapeHtml(meta)}</span>
          </span>
        </button>
      `;
    }).join("");

    wrap.querySelectorAll(".device-badge").forEach((b) => {
      b.addEventListener("click", () => {
        const id = b.getAttribute("data-dev-id");
        if (!id) return;
        if (this._wizardSelectedIds.has(id)) this._wizardSelectedIds.delete(id);
        else this._wizardSelectedIds.add(id);
        this._updateWizardDeviceBadges();
        this._syncStep3ProceedButton();
      });
    });
  }
}

if (!customElements.get("zigbee-migrator-panel")) {
  customElements.define("zigbee-migrator-panel", ZigbeeMigratorPanel);
}
