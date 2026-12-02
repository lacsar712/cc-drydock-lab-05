(function () {
  "use strict";
  var PAGE = "seaworth_cert.js";
  var UI = window.DrydockUI;
  var BONE = UI.BONE_SIGNATURE || "drydock-05-在押禁签适航闸";

  function loadRows() {
    return UI.apiGet("/api/certificates").then(function (payload) {
      return payload.items || [];
    });
  }

  function certStatusPill(status) {
    var kind = status === "正式" ? "free" : status === "草案" ? "block" : "steel";
    return UI.chip(status || "", kind);
  }

  function formalNoFromDraft(certNo) {
    if (!certNo) { return ""; }
    if (/[-_]DR$/i.test(certNo)) { return certNo.replace(/[-_]DR$/i, "-FM"); }
    return certNo + "-FM";
  }

  function renderTicket(ticket, ok, extra) {
    var host = document.getElementById("gate-ticket");
    var panel = document.getElementById("gate-ticket-panel");
    if (!host) { return; }
    host.innerHTML = "";
    if (panel) { panel.classList.remove("hidden"); }
    var card = document.createElement("div");
    card.className = "gate-ticket" + (ok ? " ok-ticket" : "");

    var h = document.createElement("h3");
    h.textContent = ok ? "✅ 过闸签发成功 · 同票交接" : "⛔ 在押禁签适航闸拒回 · 同票交接";
    card.appendChild(h);

    var row1 = document.createElement("div");
    row1.className = "gate-ticket-row";
    row1.appendChild(UI.chip(BONE, "bone"));
    if (ticket) {
      row1.appendChild(UI.chip(ticket.detention_chip || "在押", ticket.chip_kind || "detained"));
      if (ticket.vault_tag) { row1.appendChild(UI.chip("扣留签 " + ticket.vault_tag, "detained")); }
      if (ticket.ship_name) { row1.appendChild(UI.chip(ticket.ship_name, "steel")); }
    }
    card.appendChild(row1);

    var reason = document.createElement("p");
    reason.className = "gate-ticket-reason";
    reason.textContent = (ticket && ticket.reject_reason_cn) || (extra && extra.message) || "";
    card.appendChild(reason);

    if (ticket && ticket.shadow_fingerprint) {
      var fpRow = document.createElement("div");
      fpRow.className = "gate-ticket-row";
      var fpLabel = document.createElement("span");
      fpLabel.textContent = "旁路影账指纹（单列）：";
      fpRow.appendChild(fpLabel);
      fpRow.appendChild(UI.chip(ticket.shadow_fingerprint, "fingerprint"));
      card.appendChild(fpRow);
    }
    if (ok && extra && extra.certNo) {
      var okRow = document.createElement("div");
      okRow.className = "gate-ticket-row";
      okRow.appendChild(UI.chip("正式证号 " + extra.certNo, "free"));
      okRow.appendChild(UI.chip("正式表 +1（释押后）", "free"));
      card.appendChild(okRow);
    }
    host.appendChild(card);
  }

  function render() {
    loadRows().then(function (items) {
      UI.renderTable("data-table", [
        { key: 'cert_no', label: '证号' },
        { key: 'ship_name', label: '船名' },
        { key: 'detention_chip', label: '押态芯片', render: function (_v, row) { return UI.chipForRow(row); } },
        { key: 'status', label: '状态', render: function (v) { return certStatusPill(v); } },
        { key: 'vault_tag', label: '关联扣留签', render: function (v) { return v ? UI.chip(v, "detained") : document.createTextNode("—"); } },
        { key: 'issued_at', label: '签发时间' },
        {
          key: '_issue', label: '过闸签发', render: function (_v, row) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn-mini";
            btn.textContent = row.status === "草案" ? "签发正式" : "—";
            if (row.status === "草案") {
              btn.setAttribute("data-issue-draft", String(row.id));
              btn.setAttribute("data-cert-no", formalNoFromDraft(row.cert_no));
              btn.title = "对该草案执行正式签发，过在押禁签闸";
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

  function doIssue(draftId, certNo) {
    return UI.apiPost("/api/certificates/draft/" + encodeURIComponent(draftId) + "/issue", {
      cert_no: certNo
    }).then(function (payload) {
      var item = payload.item || {};
      renderTicket(null, true, { message: "正式证 " + item.cert_no + " 已入账。", certNo: item.cert_no });
      UI.flash("签发成功：" + item.cert_no, false);
      render();
      if (UI.loadGateStrip) { UI.loadGateStrip(); }
      return payload;
    }).catch(function (err) {
      var ticket = err.payload && err.payload.ticket;
      if (ticket) {
        renderTicket(ticket, false);
        UI.flash("在押禁签闸拒回：" + (ticket.reject_reason_cn || err.message), true);
      } else {
        renderTicket(null, false, { message: err.message });
        UI.flash(err.message || "签发被拒绝", true);
      }
      render();
      if (UI.loadGateStrip) { UI.loadGateStrip(); }
      throw err;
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
      lbl.textContent = "草案证号 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "cert_no";
      input.dataset.key = "cert_no";
      lbl.appendChild(input);
      host.appendChild(lbl);
    })();
    (function () {
      var lbl = document.createElement("label");
      lbl.textContent = "备注 ";
      var input = document.createElement("input");
      input.type = "text";
      input.name = "remarks";
      input.dataset.key = "remarks";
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
    UI.apiPost("/api/certificates/draft", body).then(function () {
      UI.flash("草案已登记（草案不触签发闸）", false);
      render();
    }).catch(function (err) {
      UI.flash(err.message, true);
    });
  });

  var issueForm = document.getElementById("issue-form");
  if (issueForm) {
    issueForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var draftId = document.getElementById("issue-draft-id").value.trim();
      var certNo = document.getElementById("issue-cert-no").value.trim();
      if (!draftId || !certNo) {
        UI.flash("请填写草案ID与正式证号", true);
        return;
      }
      var btn = issueForm.querySelector("button[type=submit]");
      if (btn) { btn.disabled = true; }
      doIssue(draftId, certNo).finally(function () {
        if (btn) { btn.disabled = false; }
      });
    });
  }

  // 行内『签发正式』按钮（事件委托，表格重渲染后仍有效）。
  var tableHost = document.getElementById("data-table");
  if (tableHost) {
    tableHost.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("[data-issue-draft]") : null;
      if (!btn) { return; }
      var draftId = btn.getAttribute("data-issue-draft");
      var certNo = btn.getAttribute("data-cert-no") || ("SWC-DRAFT-" + draftId + "-FM");
      var idInput = document.getElementById("issue-draft-id");
      var noInput = document.getElementById("issue-cert-no");
      if (idInput) { idInput.value = draftId; }
      if (noInput) { noInput.value = certNo; }
      doIssue(draftId, certNo);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    buildForm();
    render();
  });
})();
