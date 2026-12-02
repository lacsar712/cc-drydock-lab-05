(function () {
  "use strict";

  var NAV = [
    { href: "/ships", label: "船名册" },
    { href: "/dock-intake", label: "进坞申请" },
    { href: "/hull-thickness", label: "船体测厚" },
    { href: "/defect-grading", label: "缺陷分级" },
    { href: "/repair-orders", label: "修复工单" },
    { href: "/seaworth-cert", label: "适航放行证" },
    { href: "/detention-vault", label: "扣留匣" },
    { href: "/exit-survey", label: "出坞贯验" },
  ];

  function currentPath() {
    return window.location.pathname.replace(/\/$/, "") || "/ships";
  }

  function buildRail(activeHref) {
    var ul = document.createElement("ul");
    ul.className = "rail-list";
    NAV.forEach(function (item) {
      var li = document.createElement("li");
      var a = document.createElement("a");
      a.href = item.href;
      a.textContent = item.label;
      if (item.href === activeHref) {
        a.classList.add("active");
      }
      li.appendChild(a);
      ul.appendChild(li);
    });
    var aside = document.getElementById("rail-nav");
    if (aside) {
      aside.innerHTML = "";
      var brand = document.createElement("div");
      brand.className = "rail-brand";
      brand.innerHTML = "<span>坞检台</span><small>steel-blue rail</small>";
      aside.appendChild(brand);
      aside.appendChild(ul);
      var foot = document.createElement("div");
      foot.className = "rail-foot";
      foot.innerHTML = '<a href="/logout">退出登录</a>';
      aside.appendChild(foot);
    }
  }

  function apiGet(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (res) {
      if (!res.ok) {
        throw new Error("请求失败 " + res.status);
      }
      return res.json();
    });
  }

  function apiPost(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    }).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok) {
          var msg = (data && data.error) || "写入被拒绝";
          var err = new Error(msg);
          err.payload = data;
          err.status = res.status;
          throw err;
        }
        return data;
      });
    });
  }

  function statusPill(text) {
    var span = document.createElement("span");
    span.className = "pill";
    span.textContent = text || "";
    return span;
  }

  // drydock-05 押态芯片：与拒因中文同票交接的芯片半边。
  function chip(text, kind) {
    var span = document.createElement("span");
    span.className = "chip chip-" + (kind || "steel");
    span.textContent = text == null ? "" : String(text);
    return span;
  }

  function chipForRow(row) {
    var kind = (row && row.chip_kind) || (row && row.detention_chip === "在押" ? "detained" : "free");
    var text = (row && row.chip_text) || (row && row.detention_chip) || "";
    return chip(text, kind);
  }

  var BONE_SIGNATURE = "drydock-05-在押禁签适航闸";

  function renderGateStrip(payload) {
    var host = document.getElementById("gate-strip");
    if (!host || !payload) {
      return;
    }
    host.innerHTML = "";
    host.classList.remove("hidden");
    host.appendChild(chip(payload.bone || BONE_SIGNATURE, "bone"));
    var detained = payload.detained || [];
    if (!detained.length) {
      var ok = document.createElement("span");
      ok.className = "gate-strip-text";
      ok.textContent = "当前无在押船 · 适航写口认可签发非押集合（争用同锁 " +
        (payload.lock_name || "race_dd_det_sig_05") + "）";
      host.appendChild(ok);
      return;
    }
    var lead = document.createElement("span");
    lead.className = "gate-strip-text gate-strip-lead";
    lead.textContent = "在押禁签闸联查（释押前正式表零增）：";
    host.appendChild(lead);
    detained.forEach(function (d) {
      var c = chip(d.ship_name + "｜" + d.detention_chip + "｜" + d.vault_tag, "detained");
      c.title = d.reject_reason_cn || "";
      host.appendChild(c);
    });
  }

  function loadGateStrip() {
    return apiGet("/api/vault/gate-status")
      .then(renderGateStrip)
      .catch(function () { /* 未登录或接口缺失时静默，页面内联面板仍可用 */ });
  }

  function renderTable(targetId, columns, rows) {
    var host = document.getElementById(targetId);
    if (!host) {
      return;
    }
    var table = document.createElement("table");
    table.className = "data-table";
    var thead = document.createElement("thead");
    var hr = document.createElement("tr");
    columns.forEach(function (col) {
      var th = document.createElement("th");
      th.textContent = col.label;
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tbody = document.createElement("tbody");
    rows.forEach(function (row) {
      var tr = document.createElement("tr");
      columns.forEach(function (col) {
        var td = document.createElement("td");
        var val = row[col.key];
        if (col.render) {
          td.appendChild(col.render(val, row));
        } else {
          td.textContent = val == null ? "" : String(val);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    host.innerHTML = "";
    host.appendChild(table);
  }

  function flash(msg, isErr) {
    var bar = document.getElementById("flash-bar");
    if (!bar) {
      return;
    }
    bar.textContent = msg;
    bar.className = "flash-bar " + (isErr ? "flash-err" : "flash-ok");
    bar.classList.remove("hidden");
    window.setTimeout(function () {
      bar.classList.add("hidden");
    }, 4200);
  }

  function loadSessionBanner() {
    fetch("/session-info", { credentials: "same-origin" })
      .then(function (res) {
        return res.text();
      })
      .then(function (text) {
        var el = document.getElementById("session-banner");
        if (el) {
          el.textContent = text;
        }
      })
      .catch(function () {});
  }

  function bindWriteGuard() {
    var banner = document.getElementById("session-banner");
    if (banner && banner.textContent.indexOf("观察只读") >= 0) {
      document.querySelectorAll("[data-write-only]").forEach(function (node) {
        node.setAttribute("disabled", "disabled");
        node.title = "观察账号只读";
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    buildRail(currentPath());
    loadSessionBanner();
    loadGateStrip();
    window.setTimeout(bindWriteGuard, 300);
  });

  window.DrydockUI = {
    apiGet: apiGet,
    apiPost: apiPost,
    renderTable: renderTable,
    flash: flash,
    statusPill: statusPill,
    chip: chip,
    chipForRow: chipForRow,
    loadGateStrip: loadGateStrip,
    renderGateStrip: renderGateStrip,
    BONE_SIGNATURE: BONE_SIGNATURE,
    currentPath: currentPath,
  };
})();