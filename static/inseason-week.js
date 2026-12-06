// Week ahead tab: your roster and every NHL team over the fantasy week, as
// grids (/api/inseason/week-ahead, src/inseason/week_ahead.py).
(function () {
  "use strict";
  const { $, esc, num, api, status, md, dow, loaders, table } = window.insKit;
  let week = "auto";
  let last = null;

  // opponent ease (1.0 = average) -> 5 tint steps, hard to easy
  const tint = (e) => (e == null ? "" : `e${e < 0.9 ? 1 : e < 0.97 ? 2 : e <= 1.03 ? 3 : e <= 1.1 ? 4 : 5}`);
  const vs = (c) => `${c.home ? "" : "@"}${esc(c.opp)}`;

  loaders.week = async () => {
    status("Laying out the week…");
    try {
      last = await api(`/api/inseason/week-ahead?league=${encodeURIComponent($("league").value)}&week=${week}`);
      draw(last);
      status("");
    } catch (e) {
      $("wk-summary").innerHTML = `<div class="feed-empty">${esc(e.message)}</div>`;
      status("");
    }
  };

  document.querySelectorAll("#tab-week .seg-btn").forEach((b) => b.addEventListener("click", () => {
    week = b.dataset.week;
    loaders.week();
  }));
  $("wk-fit").addEventListener("change", () => last && drawTeams(last));

  function head(r) {
    return `<thead><tr><th></th>${r.dates.map((d, i) => {
      const n = r.nights[i];
      return `<th class="${n.off_night ? "wk-off" : ""}">${dow(d)}<br><span class="muted">${md(d)}</span></th>`;
    }).join("")}`;
  }

  function draw(r) {
    const d = r.dates;
    $("wk-title").textContent = `Week ahead: ${dow(d[0])} ${md(d[0])} to ${dow(d[d.length - 1])} ${md(d[d.length - 1])}`;
    document.querySelectorAll("#tab-week .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.week === r.week));
    const s = r.summary;
    const holes = Object.entries(s.empty_by_pos).filter(([, n]) => n > 0)
      .map(([p, n]) => `${esc(p)} ${n}`).join(", ");
    $("wk-summary").innerHTML = `
      <div class="wk-chip"><b>${num(s.value, 0)}</b><span>projected ${esc(r.unit)}</span></div>
      <div class="wk-chip"><b>${s.starts}</b><span>starts of ${s.seats} seats</span></div>
      <div class="wk-chip ${s.empty ? "warn" : ""}"><b>${s.empty}</b><span>empty seats${holes ? `: ${holes}` : ""}</span></div>
      <div class="wk-chip"><b>${s.games}</b><span>games by your players</span></div>`;

    // nights strip: NHL games as a bar, your lineup under it
    const most = Math.max(...r.nights.map((n) => n.nhl_games), 1);
    $("wk-nights").innerHTML = `<ol class="wk-nights">${r.nights.map((n) => {
      const open = Object.entries(n.empty).map(([p, k]) => `${k > 1 ? k + " " : ""}${esc(p)}`).join(", ");
      return `<li class="${n.off_night ? "off" : ""}">
        <div class="wk-day"><b>${dow(n.date)}</b> <span class="muted">${md(n.date)}</span>
          ${n.off_night ? '<span class="flag good">off-night</span>' : ""}</div>
        <div class="wk-bar" title="${n.nhl_games} NHL games"><span style="width:${Math.round(100 * n.nhl_games / most)}%"></span></div>
        <div class="muted">${n.nhl_games} NHL games</div>
        <div><b>${n.starting}</b> starting${n.bench.length ? `, ${n.bench.length} benched` : ""}</div>
        <div class="${open ? "neg" : "muted"}">${open ? `open: ${open}` : "full"}</div>
        <div class="muted">${num(n.value, 1)} ${esc(r.unit)}</div></li>`;
    }).join("")}</ol>`;

    // your roster grid
    let pos = null;
    const rows = r.mine.map((p) => {
      // same buckets the server sorts by: C, wings, D, G
      const g = p.elig.includes("C") ? "C" : p.elig.includes("D") ? "D" : p.elig.includes("G") ? "G" : "W";
      const sep = g !== pos ? ` class="wk-sep"` : "";
      pos = g;
      const cells = p.cells.map((c, i) => {
        const off = r.nights[i].off_night ? " wk-off" : "";
        if (!c) return `<td class="wk-none${off}"></td>`;
        if (c.state === "out") return `<td class="wk-out${off}">${vs(c)}<small>out</small></td>`;
        return `<td class="${tint(c.ease)} wk-${c.state}${off}" title="${esc(c.opp)}: ease ${num(c.ease, 2)}${c.slot ? `, starts at ${esc(c.slot)}` : ", bench"}">
          ${vs(c)}<small>${num(c.value, 1)}</small></td>`;
      }).join("");
      return `<tr${sep}><th><button type="button" class="plink" data-pid="${p.id}">${esc(p.name)}</button>
        <span class="muted">${esc(p.elig.join(","))} ${esc(p.team)}${p.ir ? " · IR" : ""}</span></th>${cells}
        <td class="wk-n"><b>${p.starts}</b>/${p.games}</td></tr>`;
    }).join("");
    $("wk-mine").innerHTML = `${head(r)}<th title="starts / games">Starts</th></tr></thead><tbody>${rows}</tbody>`;

    table($("wk-adds"), [
      { key: "name", label: "Player", left: true, fmt: (a) => `<button type="button" class="plink" data-pid="${a.id}">${esc(a.name)}</button>
        <span class="muted">${esc(a.elig.join(","))} ${esc(a.team)}</span>${a.waiver_until ? ` <span class="flag">waivers to ${md(a.waiver_until)}</span>` : ""}` },
      { key: "games", label: "Games" },
      { key: "fills", label: "On open nights", title: "his games on nights you have an empty seat he can take" },
      { key: "gain", label: "Adds", fmt: (a) => `<b class="pos">+${num(a.gain, 1)}</b>` },
    ], r.adds, { empty: "No free agent adds to your lineup this week.", page: 12 });
    drawTeams(r);
  }

  function drawTeams(r) {
    const f = $("wk-fit").value;
    const fit = (t) => (f === "any" ? Math.max(...Object.values(t.fit)) : t.fit[f] || 0);
    const teams = [...r.teams].sort((a, b) => fit(b) - fit(a) || b.games - a.games || b.off_nights - a.off_nights);
    const rows = teams.map((t) => `<tr><th>${esc(t.team)}</th>${t.cells.map((c, i) => {
      const off = r.nights[i].off_night ? " wk-off" : "";
      return c ? `<td class="${tint(c.ease)}${off}" title="ease ${num(c.ease, 2)}">${vs(c)}${c.b2b ? '<small class="wk-b2b">b2b</small>' : ""}</td>`
        : `<td class="wk-none${off}"></td>`;
    }).join("")}<td class="wk-n"><b>${t.games}</b></td><td class="wk-n">${t.off_nights}</td>
      <td class="wk-n">${t.b2b}</td><td class="wk-n"><b>${fit(t)}</b></td></tr>`).join("");
    $("wk-teams").innerHTML = `${head(r)}<th>Games</th><th>Off</th><th>B2B</th><th>Fit</th></tr></thead><tbody>${rows}</tbody>`;
  }
})();
