/**
 * Google Apps Script 30s Self-Refresh + 2-Way Bridge for O-Mission Crafting | SmartLead
 * Paste in Google Sheet -> Extensions -> Apps Script -> Deploy -> New deployment -> Web app (Anyone).
 * Supports:
 *   1. Self-refresh every 30 seconds directly inside the Google Sheet ("SmartLead 30s Auto-Refresh" sidebar).
 *   2. Instant inbound pushes via Web App doPost() from SmartLead Worker / n8n.
 *   3. Instant Sheet->Website two-way updates on manual cell edits via onEdit().
 */

const CONFIG = {
  LEADS_SHEET_NAME: "WhatsAppLeads",
  MESSAGES_SHEET_NAME: "WhatsAppMessages",
  ANALYTICS_SHEET_NAME: "AnalyticsSummary",
  OLD_LEADS_SHEET_NAME: "OldSheetSnapshot",
  VERIFICATION_SHEET_NAME: "VerificationHistory",
  SHARED_SECRET: "REPLACE_WITH_GOOGLE_APPS_SCRIPT_SECRET",
  SMARTLEAD_FEED_URL: "REPLACE_WITH_SMARTLEAD_FEED_URL", // GET ?secret=... returning live analyzed sheets JSON
  SMARTLEAD_EDIT_URL: "REPLACE_WITH_SMARTLEAD_EDIT_URL", // POST webhook for manual Sheet edits -> DB/Website
  SMARTLEAD_ROLLOVER_URL: "REPLACE_WITH_SMARTLEAD_ROLLOVER_URL", // POST webhook to trigger daily Old-vs-New rollover
};

function _getProp(key, fallback) {
  return PropertiesService.getScriptProperties().getProperty(key) || fallback;
}

function _getSecret() {
  return _getProp("SHARED_SECRET", CONFIG.SHARED_SECRET);
}

function _jsonOut(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function _getOrCreateSheetByIndexOrName(ss, preferredName, fallbackIndex) {
  let sh = ss.getSheetByName(preferredName);
  if (sh) return sh;
  if (fallbackIndex === 0) {
    const first = ss.getSheets()[0];
    if (first) {
      if (first.getName() !== preferredName) first.setName(preferredName);
      return first;
    }
  }
  return ss.insertSheet(preferredName);
}

function _writeMatrix(sh, headers, rows, headerColor) {
  const needCols = Math.max((headers || []).length, 1);
  const matrix = [headers || []].concat(rows || []);
  sh.clearContents();
  if (matrix.length > 0 && headers && headers.length > 0) {
    const rng = sh.getRange(1, 1, matrix.length, needCols);
    rng.setNumberFormat("@");
    rng.setValues(
      matrix.map((r) => {
        const padded = r.slice(0, needCols);
        while (padded.length < needCols) padded.push("");
        return padded.map((v) => String(v === null || v === undefined ? "" : v));
      })
    );
    sh.setFrozenRows(1);
    sh.getRange(1, 1, 1, needCols)
      .setBackground(headerColor || "#0F172A")
      .setFontColor("#F8FAFC")
      .setFontWeight("bold");
  }
}

function applySyncPayload(body) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const leadsSh = _getOrCreateSheetByIndexOrName(ss, body.leads_tab || CONFIG.LEADS_SHEET_NAME, 0);
  _writeMatrix(leadsSh, body.lead_headers || [], body.lead_rows || [], "#0F172A");

  const msgsSh = _getOrCreateSheetByIndexOrName(ss, body.messages_tab || CONFIG.MESSAGES_SHEET_NAME, -1);
  _writeMatrix(msgsSh, body.message_headers || [], body.message_rows || [], "#0F172A");

  if (body.analytics_rows && body.analytics_headers) {
    const anaSh = _getOrCreateSheetByIndexOrName(ss, body.analytics_tab || CONFIG.ANALYTICS_SHEET_NAME, -1);
    _writeMatrix(anaSh, body.analytics_headers, body.analytics_rows, "#115E59");
  }

  if (body.old_lead_rows && (body.lead_headers || []).length > 0) {
    const oldSh = _getOrCreateSheetByIndexOrName(ss, body.old_leads_tab || CONFIG.OLD_LEADS_SHEET_NAME, -1);
    _writeMatrix(oldSh, body.lead_headers || [], body.old_lead_rows, "#475569");
  }

  if (body.verification_rows && body.verification_headers) {
    const verSh = _getOrCreateSheetByIndexOrName(ss, body.verification_tab || CONFIG.VERIFICATION_SHEET_NAME, -1);
    _writeMatrix(verSh, body.verification_headers, body.verification_rows, "#1E3A8A");
  }
  SpreadsheetApp.flush();
  return {
    status: "ok",
    leads_written: (body.lead_rows || []).length,
    messages_written: (body.message_rows || []).length,
    old_leads_written: (body.old_lead_rows || []).length,
    verification_rows_written: (body.verification_rows || []).length,
    synced_at: new Date().toISOString(),
  };
}

function doGet(e) {
  const params = (e && e.parameter) || {};
  const secret = _getSecret();
  if (secret && !secret.startsWith("REPLACE_WITH_") && params.secret !== secret) {
    return _jsonOut({ status: "error", error: "unauthorized" });
  }
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = _getOrCreateSheetByIndexOrName(ss, params.tab || CONFIG.LEADS_SHEET_NAME, 0);
  const values = sh.getDataRange().getDisplayValues();
  if (!values.length) {
    return _jsonOut({ status: "ok", tab: sh.getName(), headers: [], rows: [] });
  }
  const headers = values[0].map((h) => String(h || "").trim());
  const rows = [];
  for (let i = 1; i < values.length; i++) {
    const row = values[i];
    if (!row.some((c) => String(c || "").trim() !== "")) continue;
    const obj = {};
    headers.forEach((h, idx) => {
      if (h) obj[h] = row[idx] || "";
    });
    rows.push(obj);
  }
  return _jsonOut({ status: "ok", tab: sh.getName(), headers, rows });
}

function doPost(e) {
  const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
  const secret = _getSecret();
  if (secret && !secret.startsWith("REPLACE_WITH_") && body.secret !== secret) {
    return _jsonOut({ status: "error", error: "unauthorized" });
  }
  const action = body.action || "sync_all";
  if (action === "sync_all") {
    return _jsonOut(applySyncPayload(body));
  }
  return _jsonOut({ status: "ok", action });
}

function refreshFromSmartLead() {
  const feedUrl = _getProp("SMARTLEAD_FEED_URL", CONFIG.SMARTLEAD_FEED_URL);
  const secret = _getSecret();
  if (!feedUrl || feedUrl.startsWith("REPLACE_WITH_")) {
    return { status: "unconfigured", error: "Set SMARTLEAD_FEED_URL first." };
  }
  const sep = feedUrl.indexOf("?") >= 0 ? "&" : "?";
  const resp = UrlFetchApp.fetch(feedUrl + sep + "secret=" + encodeURIComponent(secret), {
    method: "get",
    muteHttpExceptions: true,
  });
  const code = resp.getResponseCode();
  if (code < 200 || code >= 300) {
    throw new Error("Feed HTTP " + code + ": " + resp.getContentText().slice(0, 180));
  }
  const payload = JSON.parse(resp.getContentText());
  return applySyncPayload(payload);
}

function pushSheetEditToSmartLead(e) {
  const editUrl = _getProp("SMARTLEAD_EDIT_URL", CONFIG.SMARTLEAD_EDIT_URL);
  if (!editUrl || editUrl.startsWith("REPLACE_WITH_") || !e || !e.range) return;
  const sh = e.range.getSheet();
  if (sh.getName() !== CONFIG.LEADS_SHEET_NAME && sh.getSheetId() !== 0) return;
  const rowIdx = e.range.getRow();
  if (rowIdx < 2) return;
  const lastCol = sh.getLastColumn();
  if (lastCol < 1) return;
  const headers = sh.getRange(1, 1, 1, lastCol).getDisplayValues()[0];
  const rowVals = sh.getRange(rowIdx, 1, 1, lastCol).getDisplayValues()[0];
  const rowObj = {};
  headers.forEach((h, idx) => {
    if (h) rowObj[String(h).trim()] = rowVals[idx] || "";
  });
  UrlFetchApp.fetch(editUrl, {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify({ secret: _getSecret(), row: rowObj }),
    muteHttpExceptions: true,
  });
}

function onEdit(e) {
  pushSheetEditToSmartLead(e);
}

function archiveOldAndRefreshNew() {
  const rolloverUrl = _getProp("SMARTLEAD_ROLLOVER_URL", CONFIG.SMARTLEAD_ROLLOVER_URL);
  if (rolloverUrl && !rolloverUrl.startsWith("REPLACE_WITH_")) {
    const resp = UrlFetchApp.fetch(rolloverUrl, {
      method: "post",
      contentType: "application/json",
      payload: JSON.stringify({ secret: _getSecret(), force: true }),
      muteHttpExceptions: true,
    });
    if (resp.getResponseCode() >= 200 && resp.getResponseCode() < 300) {
      return refreshFromSmartLead();
    }
  }
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const leadsSh = _getOrCreateSheetByIndexOrName(ss, CONFIG.LEADS_SHEET_NAME, 0);
  const currentVals = leadsSh.getDataRange().getDisplayValues();
  if (currentVals.length > 1) {
    const oldSh = _getOrCreateSheetByIndexOrName(ss, CONFIG.OLD_LEADS_SHEET_NAME, -1);
    _writeMatrix(oldSh, currentVals[0], currentVals.slice(1), "#475569");
  }
  return refreshFromSmartLead();
}

function installDailyMidnightTrigger() {
  const triggers = ScriptApp.getProjectTriggers();
  triggers.forEach((t) => {
    if (t.getHandlerFunction() === "archiveOldAndRefreshNew") {
      ScriptApp.deleteTrigger(t);
    }
  });
  ScriptApp.newTrigger("archiveOldAndRefreshNew").timeBased().everyDays(1).atHour(0).nearMinute(5).create();
  SpreadsheetApp.getUi().alert("Installed daily 12:05 AM Old-vs-New Sheet Rollover & Verification trigger!");
}

function installEveryMinuteTrigger() {
  const triggers = ScriptApp.getProjectTriggers();
  triggers.forEach((t) => {
    if (t.getHandlerFunction() === "refreshFromSmartLead") {
      ScriptApp.deleteTrigger(t);
    }
  });
  ScriptApp.newTrigger("refreshFromSmartLead").timeBased().everyMinutes(1).create();
  SpreadsheetApp.getUi().alert("Installed 1-minute background Sheets trigger! Open 'Enable 30s Auto-Refresh Sidebar' for <= 30s live updates.");
}

function openLiveRefreshSidebar() {
  const html = HtmlService.createHtmlOutput(
    '<div style="font-family:Arial,sans-serif;padding:12px;color:#0f172a;">' +
    '<h3 style="margin:0 0 8px 0;">⚡ SmartLead 30s Live Sync</h3>' +
    '<div id="status" style="font-size:13px;color:#0369a1;margin-bottom:10px;">Starting...</div>' +
    '<button onclick="runSync()" style="padding:8px 12px;background:#0f172a;color:#fff;border:0;border-radius:6px;cursor:pointer;">Refresh Now</button>' +
    '<p style="font-size:11px;color:#64748b;margin-top:10px;">Auto-refreshes this Google Sheet from WhatsApp/SmartLead every 30 seconds while open, and keeps OldSheetSnapshot + VerificationHistory up to date.</p>' +
    '<script>' +
    'let sec=30;' +
    'function runSync(){document.getElementById("status").innerText="Syncing with SmartLead...";' +
    'google.script.run.withSuccessHandler(function(r){sec=30;document.getElementById("status").innerText="Synced "+r.leads_written+" new leads, "+r.messages_written+" msgs at "+new Date().toLocaleTimeString();})' +
    '.withFailureHandler(function(err){document.getElementById("status").innerText="Sync error: "+err.message;})' +
    '.refreshFromSmartLead();}' +
    'runSync();' +
    'setInterval(function(){sec--;if(sec<=0){runSync();}else{document.getElementById("status").innerText="Next auto-refresh in "+sec+"s";}},1000);' +
    '</script></div>'
  ).setTitle("SmartLead 30s Auto-Refresh");
  SpreadsheetApp.getUi().showSidebar(html);
}

function openVerificationDownloadsDialog() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const base = "https://docs.google.com/spreadsheets/d/" + ss.getId() + "/export";
  const newSh = ss.getSheetByName(CONFIG.LEADS_SHEET_NAME);
  const oldSh = ss.getSheetByName(CONFIG.OLD_LEADS_SHEET_NAME);
  const verSh = ss.getSheetByName(CONFIG.VERIFICATION_SHEET_NAME);
  const newGid = newSh ? newSh.getSheetId() : 0;
  const oldGid = oldSh ? oldSh.getSheetId() : newGid;
  const verGid = verSh ? verSh.getSheetId() : newGid;
  const linkBtn = (label, url, bg) =>
    '<a target="_blank" href="' + url + '" style="display:block;margin:8px 0;padding:10px 12px;background:' +
    bg + ';color:#fff;text-decoration:none;border-radius:6px;font-weight:bold;text-align:center;">' + label + '</a>';

  const html = HtmlService.createHtmlOutput(
    '<div style="font-family:Arial,sans-serif;padding:14px;color:#0f172a;">' +
    '<h3 style="margin-top:0;">📅 Download Old & New Sheets for Verification</h3>' +
    '<p style="font-size:12px;color:#475569;">Direct exports from this live spreadsheet for daily audit & reconciliation:</p>' +
    linkBtn("✨ Download New Sheet (Today CSV)", base + "?format=csv&gid=" + newGid, "#065f46") +
    linkBtn("📜 Download Old Sheet Snapshot (CSV)", base + "?format=csv&gid=" + oldGid, "#475569") +
    linkBtn("🗓️ Download Verification History (CSV)", base + "?format=csv&gid=" + verGid, "#1e3a8a") +
    linkBtn("📦 Download Full Workbook (New + Old + Diff .xlsx)", base + "?format=xlsx", "#0f172a") +
    '</div>'
  ).setWidth(400).setHeight(320);
  SpreadsheetApp.getUi().showModalDialog(html, "Daily Verification Downloads");
}

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("SmartLead 30s Sync")
    .addItem("⚡ Enable 30s Auto-Refresh Sidebar", "openLiveRefreshSidebar")
    .addItem("📥 Download Old & New Sheets for Verification", "openVerificationDownloadsDialog")
    .addItem("🔄 Refresh Sheet Now", "refreshFromSmartLead")
    .addItem("📅 Archive Old & Refresh New Sheet", "archiveOldAndRefreshNew")
    .addItem("🕛 Install Daily Midnight Rollover Trigger", "installDailyMidnightTrigger")
    .addItem("⏰ Install 1-Min Background Trigger", "installEveryMinuteTrigger")
    .addToUi();
}
