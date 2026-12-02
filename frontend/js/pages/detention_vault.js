(function () {
  "use strict";
  var PAGE = "detention_vault.js";
  var UI = window.DrydockUI;

  function loadRows() {
    return UI.apiGet("/api/vault").then(function (payload) {
      return payload.items || [];
    });
  }

  function loadShadows() {
    return UI.apiGet("/api/vault/shadows").then(function (payload) {
      return payload.items || [];
    }).catch(function () { return []; });
  }

  function statusChip(row) {
    if (row.status === "扣留中") {
      return UI.chip("扣留中·在押", "detained");
    }
    return UI.chip(row.status || "已释放", "free");
  }

  function verdictChip(v) {
    if (!v) { return document.createTextNode("—"); }
    if (v.indexOf("假绿") >= 0 || v.indexOf("异常") >= 0 || v.indexOf("禁签") >= 0) {
      return UI.chip(v, "detained");
    }
    if (v.indexOf("归档") >= 0 || v.indexOf("已拦截") >= 0) {
      return UI.chip(v, "block");
    }
    return UI.chip(v, "free");
  }

  function renderVault() {
    loadRows().then(function (items) {
      UI.renderTable("data-table", [
        { key: 'vault_tag', label: '扣留签' },
        { key: 'ship_name', label: '船名' },
        { key: 'detention_chip', label: '押态芯片', render: function (_v, row) { return UI.chipForRow(row); } },
        { key: 'status', label: '押态', render: function (_v, row) { return statusChip(row); } },
        { key: 'reason', label: '扣留原因（中文拒因同源）' },
        { key: 'held_items', label: '扣留物' },
        {
          key: '_release', label: '释押操作', render: function (_v, row) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn-mini btn-danger";
            btn.textContent = row.status === "扣留中" ? "释押" : "已释";
            if (row.status === "扣留中") {
              btn.setAttribute("data-release-id", String(row.id));
              btn.setAttribute("data-release-tag", row.vault_tag || "");
            } else {
              btn.disabled = true;
            }
            return btn;
          }
        },
      ], items);
    }).catch(function (err) {
      UI.flash(err.message || "加载失败", true);
    });
  }

  function renderShadows() {
    loadShadows().then(function (items) {
      UI.renderTable("shadow-table", [
        { key: 'fingerprint', label: '在押旁路指纹', render: function (v) { return UI.chip(v || "", "fingerprint"); } },
        { key: 'shadow_kind', label: '影类', render: function (v) { return UI.chip(v || "", v === "在押仍签影" ? "detained" : "block"); } },
        { key: 'ship_name', label: '船名' },
        { key: 'vault_tag', label: '扣留签' },
        { key: 'cert_no', label: '涉事证号' },
        { key: 'reconcile_verdict', label: '对账裁决', render: function (v) { return verdictChip(v); } },
        { key: 'created_at', label: '落账时间' },
      ], items);
    });
  }

  function renderReconcileReport(report) {
    var host = document.getElementById("reconcile-report");
    var status = document.getElementById("reconcile-status");
    if (!host || !report) { return; }
    host.innerHTML = "";

    var alertBox = document.createElement("div");
    alertBox.className = "gate-ticket" + (report.fake_green ? "" : " ok-ticket");
    var h = document.createElement("h3");
    h.textContent = report.fake_green ? "⛔ 对账发现假绿：在押影被误标可签" : "✅ 影子对账完成：双轨分列，无假绿";
    alertBox.appendChild(h);

    var sum = report.summary || {};
    var chips = [
      ["骨签 " + (report.bone || ""), "bone"],
      ["旁路影账 " + (sum.shadows || 0), "steel"],
      ["正式轨在押异常 " + (sum.formal_anomalies || 0), sum.formal_anomalies ? "detained" : "free"],
      ["在押拒签旁影 " + (sum.blocked_active || 0), sum.blocked_active ? "block" : "free"],
      ["在押船 " + (sum.detained_ships || 0), "detained"],
      ["可签非押船 " + (sum.signable_ships || 0), "free"],
      ["假绿 " + (sum.fake_green || 0), sum.fake_green ? "detained" : "free"],
      ["争用同锁 " + (report.lock_name || ""), "fingerprint"],
    ];
    var row = document.createElement("div");
    row.className = "reconcile-summary";
    chips.forEach(function (pair) { row.appendChild(UI.chip(pair[0], pair[1])); });
    alertBox.appendChild(row);

    var note = document.createElement("p");
    note.className = "reconcile-note";
    note.textContent = report.joint_check || "联查只读两轨并分列对账，旁路指纹不并轨为可签集合。";
    alertBox.appendChild(note);

    if (report.fake_green && report.fake_green_reasons && report.fake_green_reasons.length) {
      var reasons = document.createElement("div");
      reasons.className = "gate-ticket-reason";
      reasons.textContent = report.fake_green_reasons.join("；");
      alertBox.appendChild(reasons);
    }

    var fpBox = document.createElement("div");
    fpBox.className = "shadow-fp-list";
    (report.fingerprint_set || []).slice(0, 24).forEach(function (fp) {
      fpBox.appendChild(UI.chip(fp, "fingerprint"));
    });
    if ((report.fingerprint_set || []).length > 24) {
      fpBox.appendChild(UI.chip("…共 " + report.fingerprint_set.length + " 枚指纹，见上表", "steel"));
    }
    alertBox.appendChild(fpBox);

    host.appendChild(alertBox);
    if (status) {
      status.textContent = "对账时间 " + (report.generated_at || "");
    }
  }

  function runReconcile() {
    var btn = document.getElementById("reconcile-btn");
    var status = document.getElementById("reconcile-status");
    if (btn) { btn.disabled = true; }
    if (status) { status.textContent = "对账中…"; }
    UI.apiPost("/api/vault/reconcile", {}).then(function (payload) {
      renderReconcileReport(payload.report);
      renderShadows();
      UI.flash("影子对账完成：双轨不并轨，假绿=" + (payload.report.fake_green ? "是" : "否"), !payload.report.fake_green ? false : true);
      if (UI.loadGateStrip) { UI.loadGateStrip(); }
    }).catch(function (err) {
      UI.flash(err.message || "对账失败", true);
      if (status) { status.textContent = "对账失败：" + (err.message || ""); }
    }).finally(function () {
      if (btn) { btn.disabled = false; }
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
      lbl.textContent = "扣留签 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "vault_tag";
      input.dataset.key = "vault_tag";
      lbl.appendChild(input);
      host.appendChild(lbl);
    })();
    (function () {
      var lbl = document.createElement("label");
      lbl.textContent = "原因 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "reason";
      input.dataset.key = "reason";
      lbl.appendChild(input);
      host.appendChild(lbl);
    })();
    (function () {
      var lbl = document.createElement("label");
      lbl.textContent = "扣留清单 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "held_items";
      input.dataset.key = "held_items";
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
    UI.apiPost("/api/vault", body).then(function () {
      UI.flash("已入扣留匣，押态置为扣留复核", false);
      renderVault();
      renderShadows();
      if (UI.loadGateStrip) { UI.loadGateStrip(); }
    }).catch(function (err) {
      UI.flash(err.message, true);
    });
  });

  var reconcileBtn = document.getElementById("reconcile-btn");
  if (reconcileBtn) {
    reconcileBtn.addEventListener("click", runReconcile);
  }

  var tableHost = document.getElementById("data-table");
  if (tableHost) {
    tableHost.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("[data-release-id]") : null;
      if (!btn) { return; }
      var vid = btn.getAttribute("data-release-id");
      var tag = btn.getAttribute("data-release-tag") || "";
      btn.disabled = true;
      UI.apiPost("/api/vault/" + encodeURIComponent(vid) + "/release", {}).then(function () {
        UI.flash("扣留签 " + tag + " 已释押；闸锁串行完成", false);
        renderVault();
        renderShadows();
        if (UI.loadGateStrip) { UI.loadGateStrip(); }
      }).catch(function (err) {
        btn.disabled = false;
        UI.flash("释押失败：" + (err.message || ""), true);
      });
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    buildForm();
    renderVault();
    renderShadows();
  });
})();
