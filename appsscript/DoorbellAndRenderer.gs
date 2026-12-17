/**
 * Unified Zero-GCP Doorbell & Visual Sheet Renderer for NSE Swing Engine v20.0.2
 * Contains ZERO trading/scoring logic. Reads GITHUB_PAT, GITHUB_REPO, SHEET_BRIDGE_SECRET from ScriptProperties.
 */
const NSE_HOLIDAYS_ = new Set([
  "2026-01-15","2026-01-26","2026-03-03","2026-03-26","2026-03-31","2026-04-03","2026-04-14",
  "2026-05-01","2026-05-28","2026-06-26","2026-09-14","2026-10-02","2026-10-20","2026-11-10",
  "2026-11-24","2026-12-25","2027-01-26","2027-03-10","2027-03-22","2027-03-26","2027-04-14",
  "2027-04-15","2027-05-01","2027-08-15","2027-10-02","2027-11-08","2027-12-25"
]);
const RENDER_TABS_ = [
  "Portfolio_Dashboard",
  "Active_Trade_Tickets",
  "Audited_Ledger_and_Friction",
  "Opportunity_Rotation_Matrix",
  "AI_Veto_Audit_Log"
];

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu("NSE Engine v20")
    .addItem("1. Sync & Render Sheet from GitHub Now", "pullAndRenderFromGithub")
    .addItem("2. Trigger Pre-MOC Underwriter Now", "firePreMocDoorbell")
    .addItem("3. Trigger EOD Bhavcopy Audit Now", "fireEodAuditDoorbell")
    .addToUi();
}

function installDoorbellScheduler() {
  ScriptApp.getProjectTriggers().forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger("scheduleDailyDoorbellTriggers")
    .timeBased().atHour(9).nearMinute(0).everyDays(1).inTimezone("Asia/Kolkata").create();
  scheduleDailyDoorbellTriggers();
}

function scheduleDailyDoorbellTriggers() {
  const handlers = new Set(["firePreMocDoorbell", "fireMocExecuteDoorbell", "fireEodAuditDoorbell"]);
  ScriptApp.getProjectTriggers().forEach((t) => {
    if (handlers.has(t.getHandlerFunction())) ScriptApp.deleteTrigger(t);
  });
  const now = new Date();
  const istStr = Utilities.formatDate(now, "Asia/Kolkata", "yyyy-MM-dd");
  const day = Number(Utilities.formatDate(now, "Asia/Kolkata", "u"));
  if (day >= 6 || NSE_HOLIDAYS_.has(istStr)) return;

  [["15:10", "firePreMocDoorbell"], ["15:24", "fireMocExecuteDoorbell"], ["19:00", "fireEodAuditDoorbell"]].forEach(([hhmm, fn]) => {
    const fireAt = new Date(`${istStr}T${hhmm}:00+05:30`);
    if (fireAt.getTime() > Date.now() + 30000) {
      ScriptApp.newTrigger(fn).timeBased().at(fireAt).create();
    }
  });
}

function firePreMocDoorbell() { triggerGithubWorkflow_("pre_moc.yml"); }
function fireMocExecuteDoorbell() { triggerGithubWorkflow_("moc_execute.yml"); }
function fireEodAuditDoorbell() { triggerGithubWorkflow_("eod_audit.yml"); }

function triggerGithubWorkflow_(workflowFile) {
  const props = PropertiesService.getScriptProperties();
  const pat = props.getProperty("GITHUB_PAT");
  const repo = props.getProperty("GITHUB_REPO");
  if (!pat || !repo) throw new Error("Missing GITHUB_PAT or GITHUB_REPO in ScriptProperties");
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const resp = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    headers: { Authorization: `Bearer ${pat}`, Accept: "application/vnd.github+json" },
    payload: JSON.stringify({ ref: "main" }),
    muteHttpExceptions: true,
  });
  if (resp.getResponseCode() >= 300) throw new Error(`Dispatch ${workflowFile} failed (${resp.getResponseCode()}): ${resp.getContentText()}`);
}

function doPost(e) {
  let lock = null;
  try {
    const props = PropertiesService.getScriptProperties();
    const expectedSecret = props.getProperty("SHEET_BRIDGE_SECRET") || "";
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);
    if (!expectedSecret || !body || body.secret !== expectedSecret) {
      return jsonResponse_({ status: "UNAUTHORIZED" });
    }
    lock = LockService.getScriptLock();
    lock.waitLock(25000);
    if (body.action === "render_v20") {
      const updated = renderV20Payload_(body.payload || {});
      return jsonResponse_({ status: "OK", action: "render_v20", tabs_updated: updated });
    }
    if (body.action === "export_v19") {
      const exported = exportV19State_(props);
      return jsonResponse_({ status: "OK", action: "export_v19", tabs: exported.tabs, script_properties: exported.script_properties });
    }
    return jsonResponse_({ status: "UNKNOWN_ACTION" });
  } catch (err) {
    return jsonResponse_({ status: "ERROR", message: String(err && err.message ? err.message : err) });
  } finally {
    if (lock) {
      try { lock.releaseLock(); } catch (_) {}
    }
  }
}

function pullAndRenderFromGithub() {
  const props = PropertiesService.getScriptProperties();
  const pat = props.getProperty("GITHUB_PAT");
  const repo = props.getProperty("GITHUB_REPO");
  if (!pat || !repo) throw new Error("Missing GITHUB_PAT or GITHUB_REPO in ScriptProperties");
  const url = `https://api.github.com/repos/${repo}/contents/state/sheet_render_payload.json`;
  const resp = UrlFetchApp.fetch(url, {
    method: "get",
    headers: { Authorization: `Bearer ${pat}`, Accept: "application/vnd.github.raw" },
    muteHttpExceptions: true,
  });
  if (resp.getResponseCode() >= 300) throw new Error(`GitHub pull failed (${resp.getResponseCode()}): ${resp.getContentText()}`);
  const payload = JSON.parse(resp.getContentText());
  const lock = LockService.getScriptLock();
  lock.waitLock(25000);
  try {
    return renderV20Payload_(payload);
  } finally {
    lock.releaseLock();
  }
}

function renderV20Payload_(payload) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const tabs = payload.tabs || {};
  const formats = payload.formats || {};
  const counts = {};

  RENDER_TABS_.forEach((tabName) => {
    const rows = tabs[tabName] || [];
    let ws = ss.getSheetByName(tabName) || ss.insertSheet(tabName);
    ws.clear();
    ws.clearFormats();
    if (!rows.length) {
      counts[tabName] = 0;
      return;
    }
    const maxCols = rows.reduce((m, r) => Math.max(m, r.length), 1);
    const padded = rows.map((r) => (r.length === maxCols ? r : r.concat(Array(maxCols - r.length).fill(""))));
    ws.getRange(1, 1, padded.length, maxCols).setValues(padded);

    const fmt = formats[tabName] || {};
    ws.getRange(1, 1, 1, maxCols).setFontWeight("bold").setBackground("#111827").setFontColor("#F9FAFB");
    (fmt.header_rows || []).forEach((rIdx) => {
      if (rIdx <= padded.length) ws.getRange(rIdx, 1, 1, maxCols).setFontWeight("bold").setBackground("#1F2937").setFontColor("#FFFFFF");
    });
    (fmt.number_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("#,##0.00"));
    (fmt.int_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("#,##0"));
    (fmt.currency_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("₹#,##0.00"));
    if (fmt.freeze_rows) ws.setFrozenRows(fmt.freeze_rows);
    if (tabName === "Portfolio_Dashboard" && payload.banner_severity === "WARNING") {
      ws.getRange("K2").setBackground("#991B1B").setFontColor("#FFFFFF").setFontWeight("bold");
    }
    counts[tabName] = padded.length;
  });
  SpreadsheetApp.flush();
  return counts;
}

function exportV19State_(props) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const tabNames = ["Portfolio_Dashboard", "Active_Trade_Tickets", "Audited_Ledger_and_Friction", "AI_Veto_Audit_Log"];
  const tabs = {};
  tabNames.forEach((name) => {
    const ws = ss.getSheetByName(name);
    tabs[name] = ws ? ws.getDataRange().getValues() : [];
  });
  const allProps = props.getProperties();
  const filteredProps = {};
  Object.keys(allProps).forEach((k) => {
    if (/^(INIT_SL_|HIGH_WM_|LOW_WM_)/.test(k)) filteredProps[k] = allProps[k];
  });
  return { tabs: tabs, script_properties: filteredProps };
}

function jsonResponse_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
