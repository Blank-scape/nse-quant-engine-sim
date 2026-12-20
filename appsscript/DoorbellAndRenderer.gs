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
    ws.getRange(1, 1, ws.getMaxRows(), ws.getMaxColumns()).breakApart();
    ws.clear();
    ws.clearFormats();
    if (!rows.length) {
      counts[tabName] = 0;
      return;
    }
    const maxCols = rows.reduce((m, r) => Math.max(m, r.length), 1);
    const padded = rows.map((r) => (r.length === maxCols ? r : r.concat(Array(maxCols - r.length).fill(""))));
    const rngAll = ws.getRange(1, 1, padded.length, maxCols);
    rngAll.setValues(padded).setFontFamily("Inter, Roboto, Arial").setFontSize(10).setVerticalAlignment("middle");

    const fmt = formats[tabName] || {};
    ws.getRange(fmt.title_merge || ("A1:" + columnToLetter_(maxCols) + "1")).merge()
      .setFontWeight("bold").setFontSize(12).setBackground("#0B192C").setFontColor("#F8FAFC").setHorizontalAlignment("center");
    ws.setRowHeight(1, 32);
    if (padded.length >= 2) {
      ws.getRange(fmt.subtitle_merge || ("A2:" + columnToLetter_(maxCols) + "2")).merge()
        .setBackground("#172554").setFontColor("#E2E8F0").setFontStyle("italic").setFontSize(9).setHorizontalAlignment("center");
      ws.setRowHeight(2, 24);
    }
    (fmt.section_rows || []).forEach((rIdx) => {
      if (rIdx <= padded.length) {
        ws.getRange(rIdx, 1, 1, maxCols).merge().setFontWeight("bold").setFontSize(10).setBackground("#1D4ED8").setFontColor("#FFFFFF").setHorizontalAlignment("left");
        ws.setRowHeight(rIdx, 26);
      }
    });
    (fmt.header_rows || []).forEach((rIdx) => {
      if (rIdx <= padded.length) {
        ws.getRange(rIdx, 1, 1, maxCols).setFontWeight("bold").setBackground("#1E293B").setFontColor("#FFFFFF").setHorizontalAlignment("center").setWrap(true);
        ws.setRowHeight(rIdx, 28);
      }
    });
    (fmt.merge_ranges || []).forEach((a1) => ws.getRange(a1).merge());
    if (fmt.zebra_start && padded.length >= fmt.zebra_start) {
      for (let r = fmt.zebra_start; r <= padded.length; r++) {
        if ((r - fmt.zebra_start) % 2 === 1) ws.getRange(r, 1, 1, maxCols).setBackground("#F8FAFC");
      }
    }
    (fmt.summary_rows || []).forEach((rIdx) => {
      if (rIdx <= padded.length) ws.getRange(rIdx, 1, 1, maxCols).setFontWeight("bold").setBackground("#EFF6FF");
    });
    if (fmt.kpi_row && fmt.kpi_row <= padded.length) {
      ws.getRange(fmt.kpi_row, 1, 1, maxCols).setFontWeight("bold").setFontSize(11).setHorizontalAlignment("center");
      ws.setRowHeight(fmt.kpi_row, 30);
    }
    (fmt.number_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("#,##0.00"));
    (fmt.pct_label_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat('0.00"%"'));
    (fmt.int_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("#,##0"));
    (fmt.currency_ranges || []).forEach((a1) => ws.getRange(a1).setNumberFormat("₹#,##0.00"));
    (fmt.centered_ranges || []).forEach((a1) => ws.getRange(a1).setHorizontalAlignment("center"));
    (fmt.pnl_ranges || []).forEach((a1) => {
      const r = ws.getRange(a1);
      r.getValues().forEach((rowVals, ri) => rowVals.forEach((v, ci) => {
        if (typeof v === "number") r.getCell(ri + 1, ci + 1).setFontWeight("bold").setFontColor(v > 0 ? "#15803D" : (v < 0 ? "#B91C1C" : "#334155"));
      }));
    });
    if (fmt.freeze_rows) ws.setFrozenRows(fmt.freeze_rows);
    if (tabName === "Portfolio_Dashboard") {
      ws.getRange("J1:K2").setFontStyle("normal").setFontWeight("bold").setBackground("#0F172A").setFontColor("#F8FAFC");
      ws.getRange("A6:B6").setFontWeight("bold").setBackground("#F8FAFC");
      ws.setRowHeight(6, 34);
      if (payload.banner_severity === "WARNING") ws.getRange("K2").setBackground("#991B1B").setFontColor("#FFFFFF");
      else ws.getRange("K2").setBackground("#166534").setFontColor("#DCFCE7");
    }
    if (padded.length > 3) {
      ws.getRange(3, 1, padded.length - 2, maxCols).setBorder(true, true, true, true, true, true, "#CBD5E1", SpreadsheetApp.BorderStyle.SOLID);
    }
    const widths = fmt.col_widths || [];
    for (let c = 1; c <= maxCols; c++) {
      if (widths[c - 1]) ws.setColumnWidth(c, widths[c - 1]);
      else ws.autoResizeColumn(c);
    }
    counts[tabName] = padded.length;
  });
  const legacyTab = ss.getSheetByName("Evolutionary_Rulebook_Memory");
  if (legacyTab && !legacyTab.isSheetHidden()) {
    legacyTab.hideSheet();
  }
  SpreadsheetApp.flush();
  return counts;
}

function columnToLetter_(col) {
  let temp, letter = "";
  while (col > 0) {
    temp = (col - 1) % 26;
    letter = String.fromCharCode(temp + 65) + letter;
    col = (col - temp - 1) / 26;
  }
  return letter;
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
