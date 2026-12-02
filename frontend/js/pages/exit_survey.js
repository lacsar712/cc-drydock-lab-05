(function () {
  "use strict";
  var PAGE = "exit_survey.js";
  var UI = window.DrydockUI;

  // 与 backend/services/exit_survey.py CHECKLIST_LABELS 同源（drydock-05 增 detention_clear）。
  var CHECKLIST_LABELS = {
    hull_repair: "修复工单全关闭",
    thickness_ok: "船体测厚无不合格",
    cert_ready: "持正式适航证",
    detention_clear: "扣留匣已释押（在押禁签闸联查）"
  };
  var CHECKLIST_ORDER = ["hull_repair", "thickness_ok", "cert_ready", "detention_clear"];

  function loadRows() {
    return UI.apiGet("/api/surveys").then(function (payload) {
      return payload.items || [];
    });
  }

  function parseChecklist(raw) {
    if (!raw) { return {}; }
    if (typeof raw === "object") { return raw; }
    try { return JSON.parse(raw); } catch (e) { return {}; }
  }

  function resultChip(row) {
    if (row.result === "通过") { return UI.chip("通过", "free"); }
    if (row.result === "不通过") { return UI.chip("不通过", "detained"); }
    return UI.chip(row.result || "待贯验", "block");
  }

  function gateChip(row) {
    if (row.gate_clearance === "已放行") { return UI.chip("已放行", "free"); }
    if (row.gate_clearance === "未放行") { return UI.chip("未放行", "detained"); }
    return UI.chip(row.gate_clearance || "—", "steel");
  }

  function renderChecklist(raw) {
    var box = document.createElement("div");
    box.className = "checklist-cell";
    var data = parseChecklist(raw);
    var keys = CHECKLIST_ORDER.filter(function (k) { return Object.prototype.hasOwnProperty.call(data, k); });
    Object.keys(data).forEach(function (k) {
      if (keys.indexOf(k) < 0) { keys.push(k); }
    });
    if (!keys.length) {
      box.textContent = "—";
      return box;
    }
    keys.forEach(function (k) {
      var ok = !!data[k];
      var span = document.createElement("span");
      span.className = ok ? "checklist-ok" : "checklist-bad";
      span.textContent = (ok ? "✓ " : "✗ ") + (CHECKLIST_LABELS[k] || k);
      span.title = k + "=" + (ok ? "true" : "false") + "（完验时按当前链路实时重建）";
      box.appendChild(span);
    });
    return box;
  }

  function render() {
    loadRows().then(function (items) {
      UI.renderTable("data-table", [
        { key: 'survey_no', label: '贯验号' },
        { key: 'ship_name', label: '船名' },
        { key: 'result', label: '贯验结果', render: function (_v, row) { return resultChip(row); } },
        { key: 'gate_clearance', label: '门禁', render: function (_v, row) { return gateChip(row); } },
        { key: 'checklist_json', label: '贯验检查单（含在押闸联查）', render: function (v) { return renderChecklist(v); } },
        {
          key: '_complete', label: '完验操作', render: function (_v, row) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn-mini btn-accent";
            if (row.result === "通过" && row.gate_clearance === "已放行") {
              btn.textContent = "已完验放行";
              btn.disabled = true;
            } else {
              btn.textContent = "实时完验";
              btn.setAttribute("data-complete-id", String(row.id));
              btn.setAttribute("data-complete-no", row.survey_no || "");
              btn.title = "完验时实时重建检查单；在押船必判不通过、未放行，船不会置已出坞";
            }
            return btn;
          }
        },
      ], items);
    }).catch(function (err) {
      UI.flash(err.message || "加载失败", true);
    });
  }

  function completeSurvey(id, no, btn) {
    if (btn) { btn.disabled = true; }
    UI.apiPost("/api/surveys/" + encodeURIComponent(id) + "/complete", {}).then(function (payload) {
      var row = payload.item || {};
      if (row.result === "通过") {
        UI.flash("贯验 " + (no || id) + " 通过，门禁已放行，船态置「已出坞」", false);
      } else {
        UI.flash("贯验 " + (no || id) + " 判定「不通过 / 未放行」：检查单含在押闸联查，押态未解除不得出坞", true);
      }
      render();
      if (UI.loadGateStrip) { UI.loadGateStrip(); }
    }).catch(function (err) {
      if (btn) { btn.disabled = false; }
      UI.flash("完验失败：" + (err.message || ""), true);
    });
  }

  function buildForm() {
    var host = document.getElementById("form-fields");
    if (!host) { return; }
    host.innerHTML = "";
    (function () {
      var lbl = document.createElement("label");
      lbl.textContent = "船舶ID ";
      var input = document.createElement("input");
      input.type = "number";
      input.name = "ship_id";
      input.dataset.key = "ship_id";
      lbl.appendChild(input);
      host.appendChild(lbl);
    })();
    (function () {
      var lbl = document.createElement("label");
      lbl.textContent = "贯验单号 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "survey_no";
      input.dataset.key = "survey_no";
      lbl.appendChild(input);
      host.appendChild(lbl);
    })();
  }

  function readForm() {
    var data = {};
    document.querySelectorAll("#action-form [data-key]").forEach(function (node) {
      var key = node.dataset.key;
      if (node.type === "number") {
        data[key] = Number(node.value);
      } else {
        data[key] = node.value;
      }
    });
    return data;
  }

  document.getElementById("action-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var body = readForm();
    UI.apiPost("/api/surveys", body).then(function () {
      UI.flash("贯验单已创建（检查单按当前链路生成）", false);
      render();
    }).catch(function (err) {
      UI.flash(err.message, true);
    });
  });

  var tableHost = document.getElementById("data-table");
  if (tableHost) {
    tableHost.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("[data-complete-id]") : null;
      if (!btn) { return; }
      completeSurvey(btn.getAttribute("data-complete-id"), btn.getAttribute("data-complete-no"), btn);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    buildForm();
    render();
  });
})();
