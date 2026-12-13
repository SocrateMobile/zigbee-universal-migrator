# Zigbee Universal Migrator (`custom_components/zigbee_migrator`)

Intégration Home Assistant (compatible HACS) permettant de migrer vos réseaux Zigbee et vos entités **sans casser vos automatisations, tableaux de bord ou historiques Recorder**, entre machines, entre piles Zigbee universelles, et depuis les passerelles propriétaires.

---

## Fonctionnalités principales

1. **Migration inter-machines (ex: Raspberry Pi → NUC / Proxmox)**
   - Export et import de paquets chiffrés `.zbmig` (AES-256-GCM + PBKDF2-HMAC-SHA256).
   - Marge de sécurité automatique sur le `frame_counter` (`+2500` par défaut) pour éviter tout blocage anti-rejeu.
2. **Migration réseau sans ré-appairage + remappage d'entités**
   - Support bidirectionnel **ZHA ↔ Zigbee2MQTT ↔ deCONZ ↔ ZiGate**.
   - Import d'archives **Jeedom** (`zigbee` / `JeeZigbee`), **Domoticz** (`Zigbee4Domoticz`) et **ioBroker.zigbee**.
3. **Passerelles propriétaires & Ré-appairage guidé temps réel**
   - Extraction des métadonnées (noms, pièces, `entity_id`, `device_class`, métadonnées constructeur) depuis **Philips Hue, Aqara/Xiaomi, Tuya/LocalTuya/Lidl, IKEA Trådfri/Dirigera, SonoffLAN, Legrand Netatmo, Hubitat, Homey, SmartThings**.
   - Assistant temps réel avec score de confiance, archivage `_legacy` des anciennes entités et renommage atomique via les API officielles HA.
4. **Générateur universel de Quirks ZHA v2 & External Converters Z2M**
   - Traduction croisée automatique Z2M `exposes` → `QuirkBuilder` (`/config/custom_zha_quirks/`) et ZHA → `modernExtend` (`/config/zigbee2mqtt/external_converters/`).
   - Sniffer temps réel des DataPoints Tuya `0xEF00` (`zigbee_migrator/start_dp_sniffer`) avec compilation immédiate.
5. **Sécurité & Rollback atomique**
   - Snapshot horodaté automatique dans `/config/.storage/zigbee_migrator_backups/` avant toute écriture ou arrêt de service.

---

## Installation via HACS

1. Dans Home Assistant, ouvrez **HACS → Intégrations → Menu (⋮) → Dépôts personnalisés**.
2. Ajoutez l'URL de ce dépôt avec la catégorie **Intégration**.
3. Installez **Zigbee Universal Migrator** puis redémarrez Home Assistant.
4. Allez dans **Paramètres → Appareils et services → Ajouter une intégration → Zigbee Universal Migrator**.

---

## Procédures pas-à-pas

### Scénario 1 : Migration inter-machines (Raspberry Pi → NUC / Proxmox)

1. **Sur l'ancienne machine (Raspberry Pi) :**
   - Appelez le service `zigbee_migrator.export_network` (ou passez par l'onglet Export du panneau latéral) :
     ```yaml
     service: zigbee_migrator.export_network
     data:
       source_stack: zha # ou zigbee2mqtt, deconz
       output_path: /config/.storage/migration_nuc.zbmig
       password: "VotreMotDePasseRobuste"
       frame_counter_margin: 2500
     ```
2. **Transférez le fichier** `/config/.storage/migration_nuc.zbmig` vers la nouvelle machine (NUC/Proxmox) et branchez votre coordinateur USB (ou configurez votre coordinateur réseau `socket://ip:port`).
3. **Sur la nouvelle machine :**
   - Appelez `zigbee_migrator.import_network` :
     ```yaml
     service: zigbee_migrator.import_network
     data:
       bundle_path: /config/.storage/migration_nuc.zbmig
       password: "VotreMotDePasseRobuste"
       target_stack: zha # ou zigbee2mqtt
       auto_generate_quirks: true
     ```
   - L'orchestrateur crée un snapshot de sécurité, arrête la pile cible, injecte la `network_key`, le `pan_id`, le canal et la table des nœuds, génère les quirks nécessaires, redémarre la pile et remappe vos entités.

---

### Scénario 2 : Migration ZHA ↔ Zigbee2MQTT ↔ deCONZ (sans ré-appairage)

1. Exécutez d'abord un audit via WebSocket (`zigbee_migrator/audit`) ou le panneau latéral pour vérifier les piles détectées et la compatibilité matérielle IEEE (TI CC2652 / Silicon Labs EZSP / ConBee).
2. Lancez la commande WebSocket `zigbee_migrator/migrate` en précisant `source_stack` et `target_stack` (ex: `zha` → `zigbee2mqtt`).
3. Un backup complet est créé dans `/config/.storage/zigbee_migrator_backups/`. En cas d'erreur, un **rollback atomique** restaure automatiquement l'état initial.
4. Consultez le rapport post-migration : entités migrées avec succès, entités orphelines éventuelles et automatisations impactées.

---

### Scénario 3 : Passerelles propriétaires (Hue, Aqara, Tuya, Trådfri…) → ZHA / Z2M

1. Lancez la session de ré-appairage guidé via `zigbee_migrator/pairing/start` en sélectionnant la pile cible (`zha` ou `zigbee2mqtt`).
2. Passez un appareil en mode appairage sur ZHA ou Zigbee2MQTT.
3. L'assistant détecte l'arrivée de l'appareil en direct et propose les correspondances triées par **score de confiance** (fabricant normalisé, modèle, domaines d'entités, ou adresse IEEE).
4. Validez en 1 clic (`zigbee_migrator/pairing/confirm`) :
   - L'ancienne entité du hub propriétaire est renommée avec le suffixe `_legacy` et désactivée (historique Recorder conservé).
   - La nouvelle entité reçoit exactement l'ancien `entity_id`, le nom personnalisé et la pièce.

---

### Scénario 4 : Générateur de Quirks ZHA v2 & Sniffer Tuya `0xEF00`

1. Pour un appareil Tuya inconnu, démarrez le sniffer pendant 30 à 60 secondes :
   ```yaml
   service: zigbee_migrator.start_dp_sniffer
   data:
     ieee_address: "a4:c1:38:12:34:56:78:90"
     duration_seconds: 45
   ```
2. Manipulez physiquement l'appareil (mouvement, bouton, variation de luminosité) pour observer les `dp_id`, leur type (`bool`, `value`, `enum`) et leurs bornes min/max.
3. Assignez les rôles Home Assistant et générez le Quirk ou Converter :
   ```yaml
   service: zigbee_migrator.generate_quirk
   data:
     target_stack: zha # ou zigbee2mqtt
     manufacturer: "_TZE200_ztc6ggyl"
     model: "TS0601"
     ieee_address: "a4:c1:38:12:34:56:78:90"
     role_assignments:
       1: presence
       104: illuminance
       9: target_distance
   ```
   - Pour **ZHA**, le fichier Python `QuirkBuilder` est écrit dans `/config/custom_zha_quirks/` et `configuration.yaml` est mis à jour automatiquement.
   - Pour **Zigbee2MQTT**, le fichier JS `modernExtend` est écrit dans `/config/zigbee2mqtt/external_converters/`.
