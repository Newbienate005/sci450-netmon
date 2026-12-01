/* netmon dashboard behaviour: local times, live status refresh, charts. No framework. */
(function () {
  "use strict";

  // ---------------------------------------------------- UTC -> local times
  function fmt(d, withDate) {
    const opts = { hour: "2-digit", minute: "2-digit", second: "2-digit" };
    if (withDate) Object.assign(opts, { day: "numeric", month: "short" });
    return d.toLocaleString(undefined, opts);
  }
  function localiseTimes(root) {
    (root || document).querySelectorAll("time[datetime]").forEach(function (el) {
      const d = new Date(el.getAttribute("datetime"));
      if (isNaN(d)) return;
      const today = new Date().toDateString() === d.toDateString();
      el.textContent = fmt(d, !today);
      el.title = d.toLocaleString() + " (UTC " + el.getAttribute("datetime") + ")";
    });
  }
  localiseTimes();

  // ------------------------------------------------------- "/" focuses search
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t.matches && t.matches("input, textarea, select, [contenteditable]")) return;
    const s = document.querySelector("[data-search]");
    if (s) { e.preventDefault(); s.focus(); }
  });

  // ------------------------------------------------------ live overview refresh
  const overview = document.querySelector("[data-overview]");
  if (overview) {
    const intervalMs = Math.max(5, Number(overview.dataset.interval || 10)) * 1000;
    const refresh = function () {
      fetch("/api/status", { headers: { "Accept": "application/json" } })
        .then(function (r) { if (r.status === 401) { location.reload(); } return r.json(); })
        .then(function (data) {
          data.devices.forEach(function (d) {
            const row = overview.querySelector('tr[data-device="' + CSS.escape(d.name) + '"]');
            if (!row) return;
            const badge = row.querySelector("[data-status]");
            badge.textContent = d.status;
            badge.className = "badge s-" + d.status.replace(" ", "-");
            row.querySelector("[data-rtt]").textContent = d.rtt_ms == null ? "–" : d.rtt_ms.toFixed(1) + " ms";
            row.querySelector("[data-loss]").textContent = d.loss_pct == null ? "–" : d.loss_pct.toFixed(1) + "%";
            row.querySelector("[data-details]").textContent = d.details || "";
          });
          Object.keys(data.counts).forEach(function (k) {
            const el = overview.querySelector('[data-count="' + k + '"]');
            if (el) el.textContent = data.counts[k];
          });
          const unr = overview.querySelector('[data-count="UNREACHABLE_FLAPPING"]');
          if (unr) unr.textContent = data.counts.UNREACHABLE + data.counts.FLAPPING;
          const inc = overview.querySelector("[data-open-incidents]");
          if (inc) inc.textContent = data.open_incidents;
          const banner = document.querySelector("[data-stale]");
          if (banner) banner.hidden = data.monitor_running;
          const upd = overview.querySelector("[data-updated]");
          if (upd && data.last_poll) { upd.setAttribute("datetime", data.last_poll); localiseTimes(upd.parentNode); }
        })
        .catch(function () { /* keep showing the last data; next refresh will retry */ });
    };
    setInterval(refresh, intervalMs);
  }

  // -------------------------------------------------------------------- charts
  if (!window.Chart) return;
  const css = getComputedStyle(document.documentElement);
  const v = function (name) { return css.getPropertyValue(name).trim(); };
  Chart.defaults.color = v("--muted");
  Chart.defaults.borderColor = v("--border");
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  Chart.defaults.animation = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 200 };

  function lineChart(canvas, labels, data, color, unit, threshold) {
    const datasets = [{ data: data, borderColor: color, backgroundColor: color, borderWidth: 1.5,
                        pointRadius: 0, pointHitRadius: 6, spanGaps: false, tension: 0.2 }];
    if (threshold != null) {
      datasets.push({ data: labels.map(function () { return threshold; }), borderColor: v("--warn"),
                      borderDash: [4, 4], borderWidth: 1, pointRadius: 0, label: "warning threshold" });
    }
    return new Chart(canvas, {
      type: "line", data: { labels: labels, datasets: datasets },
      options: {
        maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
        plugins: { legend: { display: false },
                   tooltip: { callbacks: { label: function (c) {
                     return c.parsed.y == null ? "no data" : c.parsed.y.toFixed(1) + " " + unit +
                       (c.datasetIndex === 1 ? " (warning threshold)" : ""); } } } },
        scales: { x: { ticks: { maxTicksLimit: 8, maxRotation: 0 } },
                  y: { beginAtZero: true, title: { display: true, text: unit } } }
      }
    });
  }

  const device = document.querySelector("[data-series-url]");
  if (device) {
    const msg = function (id, text) {
      const el = document.getElementById(id);
      if (el) { el.textContent = text; el.hidden = !text; }
    };
    fetch(device.dataset.seriesUrl)
      .then(function (r) { return r.json(); })
      .then(function (s) {
        const pts = s.points;
        ["msg-rtt", "msg-loss", "msg-down"].forEach(function (id) {
          msg(id, pts.length ? "" : "No measurements in this period yet.");
        });
        if (!pts.length) return;
        const long = (pts[pts.length - 1].t - pts[0].t) > 86400;
        const labels = pts.map(function (p) {
          const d = new Date(p.t * 1000);
          return long ? d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
                      : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
        });
        const th = JSON.parse(device.dataset.thresholds);
        lineChart(document.getElementById("chart-rtt"), labels, pts.map(function (p) { return p.rtt_ms; }),
                  v("--accent"), "ms", th.latency_warn_ms);
        lineChart(document.getElementById("chart-loss"), labels, pts.map(function (p) { return p.loss_pct; }),
                  v("--flap"), "%", th.loss_warn_pct);
        new Chart(document.getElementById("chart-down"), {
          type: "bar",
          data: { labels: labels, datasets: [{ data: pts.map(function (p) { return p.down_pct; }),
                  backgroundColor: v("--crit"), barPercentage: 1, categoryPercentage: 1 }] },
          options: { maintainAspectRatio: false,
                     plugins: { legend: { display: false },
                                tooltip: { callbacks: { label: function (c) { return c.parsed.y.toFixed(0) + "% of polls down"; } } } },
                     scales: { x: { ticks: { maxTicksLimit: 8, maxRotation: 0 } },
                               y: { min: 0, max: 100, title: { display: true, text: "% polls down" } } } }
        });
      })
      .catch(function () {
        ["msg-rtt", "msg-loss", "msg-down"].forEach(function (id) { msg(id, "Couldn't load the graph data. Reload the page to try again."); });
      });
  }

  const report = document.getElementById("report-data");
  if (report) {
    const rows = JSON.parse(report.textContent).filter(function (r) { return r.availability_pct != null; });
    const canvas = document.getElementById("chart-availability");
    if (rows.length && canvas) {
      new Chart(canvas, {
        type: "bar",
        data: { labels: rows.map(function (r) { return r.device; }),
                datasets: [{ data: rows.map(function (r) { return r.availability_pct; }),
                             backgroundColor: rows.map(function (r) {
                               return r.availability_pct >= 99.9 ? v("--ok") : r.availability_pct >= 99 ? v("--warn") : v("--crit"); }) }] },
        options: { indexAxis: "y", maintainAspectRatio: false,
                   plugins: { legend: { display: false },
                              tooltip: { callbacks: { label: function (c) { return c.parsed.x.toFixed(2) + "% available"; } } } },
                   scales: { x: { min: Math.max(0, Math.floor(Math.min.apply(null, rows.map(function (r) { return r.availability_pct; })) - 1)),
                                  max: 100, title: { display: true, text: "availability %" } } } }
      });
    } else {
      const m = document.getElementById("msg-availability");
      if (m) m.hidden = false;
    }
  }
})();
