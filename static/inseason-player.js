// Player detail dialog: tap a player's name in the roster / free-agent
// tables. Summary + per-game stats (/api/inseason/player/<id>), then this
// season's weekly fantasy points chart and game log
// (/api/inseason/player/<id>/games). Uses window.insKit.
(function () {
  "use strict";
  const { $, esc, num, signed, api, verdict, pct, md, params, cls, trendTxt } = window.insKit;
  // the weekly chart re-reads its width when the theme or window changes
  const dlg = $("player-dlg");
  const LABELS = { goals: "G", assists: "A", pp_points: "PPP", sh_points: "SHP", shots: "SOG",
    hits: "HIT", blocks: "BLK", games_started: "GS", wins: "W", saves: "SV",
    shots_against: "SA", goals_against: "GA", shutouts: "SO", save_pct: "SV%" };
  const stat = (k, v) => (v == null ? "–" : k === "save_pct" ? Number(v).toFixed(3) : num(v));
  let seq = 0;

  document.addEventListener("click", (e) => {
    const b = e.target.closest(".plink");
    if (b) open(b.dataset.pid);
  });
  $("pd-close").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });  // backdrop

  async function open(pid) {
    const mine = ++seq;
    $("pd-name").textContent = "Loading…";
    $("pd-body").innerHTML = "";
    if (!dlg.open) dlg.showModal();
    try {
      const p = await api(`/api/inseason/player/${pid}?${params()}`);
      if (mine !== seq) return;
      $("pd-name").textContent = p.name;
      $("pd-body").innerHTML = summary(p) + '<div id="pd-games"><p class="hint">Loading games…</p></div>';
      if (p.position !== "G") whatif(p);
      const g = await api(`/api/inseason/player/${pid}/games?league=${encodeURIComponent(p.league)}`);
      if (mine !== seq) return;
      drawGames(g);
    } catch (err) {
      if (mine !== seq) return;
      $("pd-body").insertAdjacentHTML("beforeend", `<p class="status err">${esc(err.message)}</p>`);
    }
  }

  function trendTile(p) {
    const t = p.trend || {}, per = p.position === "G" ? "start" : "game";
    if (t.per_game == null) return [`Last ${p.trend_days} days`, "–", `${t.games || 0} ${per}s: too few to read`];
    return [`Last ${p.trend_days} days`, `${num(t.per_game)} <span class="${cls(t.diff)}">${trendTxt(t.pct, t.diff)}</span>`,
      `${t.games} ${per}s, vs ${num(t.base)} projected`];
  }

  function summary(p) {
    const f = p.form, u = p.unit;
    const tiles = [
      ["Preseason", num(f.prior), `${u} / game`],
      ["This season", num(f.observed), f.vs_prior_pct == null ? `${u} / game` : `${pct(f.vs_prior_pct)} vs preseason`],
      ["Projection", num(f.blended), `${u} / game played`],
      p.position !== "G" && f.avail === 1
        ? ["Games", `${p.gp}`, "played; counted for every team game"]
        : ["Plays", f.avail == null ? "–" : `${Math.round(f.avail * 100)}%`, "of team games"],
      ["Value", num(f.team_game), `vs ${num(p.replacement_pg)} free-agent bar`],
      ["Rest of season", `<span class="${cls(p.ros_vs_replacement)}">${signed(p.ros_vs_replacement, 0)}</span>`,
        `${u} vs a free agent, ${p.ros_games} games to ${md(p.ros_end)}` +
        (p.focus_weights && (p.focus_weights[0] !== 1 || p.focus_weights[1] !== 1)
          ? `; regular games x${p.focus_weights[0]}, playoff games x${p.focus_weights[1]}` +
            (p.ros_playoff_games != null ? ` (${p.ros_playoff_games} in the playoffs)` : "")
          : "")],
      trendTile(p),
      toiTile(p),
    ].filter(Boolean);
    const keys = Object.keys(p.blended).filter((k) => LABELS[k]);
    return `<p class="pd-sub">${verdict(p.verdict)} <span>${esc(p.position)}, ${esc(p.team || "–")}, ${p.gp} games played</span>
        <span class="muted">NHL stats through ${esc(p.as_of)}</span></p>
      ${injuryBlock(p)}
      <div class="pd-tiles">${tiles.map(([l, v, s]) =>
        `<div><span class="muted">${l}</span><b>${v}</b><span class="muted">${esc(s)}</span></div>`).join("")}</div>
      ${deployment(p)}${p.position !== "G" ? '<div id="pd-whatif" class="pd-whatif"></div>' : ""}${luckBlock(p)}${advBlock(p)}${inputs(p)}
      <h3>Per ${p.position === "G" ? "start" : "game"}</h3>
      <div class="scroll"><table class="pd-stats"><thead><tr><th class="l"></th>${keys.map((k) => `<th>${LABELS[k]}</th>`).join("")}</tr></thead>
        <tbody>${[["Preseason", p.prior], ["This season", p.observed], ["Blend", p.blend_raw],
            ["Projection", p.blended]].filter(([, d]) => d).map(([l, d]) =>
          `<tr${l === "Projection" ? ' class="pd-proj"' : ""}><td class="l">${l}</td>${keys.map((k) => `<td>${stat(k, (d || {})[k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>
      ${p.blend_raw ? '<p class="muted pd-note">Blend: preseason and this season weighted by games played. Projection: the blend after the adjustments above (shooting %, assists luck, ice time).</p>' : ""}`;
  }

  // Line, PP unit and linemates from the last games' shift charts, and
  // ice time over the last week vs the three weeks before (lines.py)
  function deployment(p) {
    const r = p.role;
    if (!r || p.position === "G") return "";
    const usual = [r.usual_line, r.usual_pp || (r.games > 1 ? "no PP" : null)].filter(Boolean).join(", ");
    const move = r.change ? ` <span class="flag ${r.change === "up" ? "good" : ""}">${r.change === "up" ? "promoted" : "demoted"}</span>` : "";
    const rows = [];
    if (r.label || r.line || r.pp) rows.push(`<b>${esc(r.label || "Depth role")}</b> in his last game${r.date ? ` (${md(r.date)})` : ""}${move}`
      + (usual && r.change ? `<br><span class="muted">Before that, usually ${esc(usual)}</span>` : ""));
    if (r.mates && r.mates.length) rows.push(`Linemates at 5-on-5: ${r.mates.map((m) =>
      `<button type="button" class="plink" data-pid="${m.id}">${esc(m.name)}</button>`).join(", ")}`);
    if (r.recent_pp_toi != null || r.prior_pp_toi != null) {
      const d = (r.recent_pp_toi ?? 0) - (r.prior_pp_toi ?? 0);
      rows.push(`Power-play time per game: <b>${mmss(r.recent_pp_toi)}</b> last 7 days, ${mmss(r.prior_pp_toi)} the 3 weeks before`
        + (Math.abs(d) >= 30 ? ` <span class="${d > 0 ? "pos" : "neg"}">(${d > 0 ? "+" : "−"}${mmss(Math.abs(d))})</span>` : ""));
    }
    if (r.recent_toi != null) rows.push(`Ice time per game: <b>${mmss(r.recent_toi)}</b> last 7 days, ${mmss(r.prior_toi)} before`);
    if (r.pp_share != null || r.es_share != null) {
      const team = esc(p.team || "his team");
      rows.push(`Share of ${team}'s ice time, last ${r.games} game${r.games === 1 ? "" : "s"}: `
        + `<b>${Math.round((r.pp_share ?? 0) * 100)}%</b> of the power play, `
        + `${Math.round((r.es_share ?? 0) * 100)}% at even strength <span class="muted">(a top-line forward is about 35%)</span>`);
    }
    return rows.length ? `<h3>Deployment</h3><ul class="pd-list">${rows.map((x) => `<li>${x}</li>`).join("")}</ul>` : "";
  }

  // Shooting / save luck (luck.py)
  function luckBlock(p) {
    const l = p.luck;
    if (!l) return "";
    const g = p.position === "G";
    const pctTxt = (x) => (g ? `.${String(Math.round(x * 1000)).padStart(3, "0")}` : `${(x * 100).toFixed(1)}%`);
    const goals = Math.abs(l.luck).toFixed(1);
    const say = g
      ? (l.luck >= 0 ? `${goals} fewer goals against than his usual save % would give` : `${goals} more goals against than his usual save % would give`)
      : (l.luck >= 0 ? `${goals} more goals than his shots usually produce` : `${goals} fewer goals than his shots usually produce`);
    const pts = l.points != null && Math.abs(l.points) >= 1 ? `, about ${signed(l.points, 0)} ${p.unit}` : "";
    const verdictTxt = l.status === "hot" ? "Expect this to cool off: a sell-high, not one to pay for."
      : l.status === "cold" ? "Expect this to come back: a buy-low, not one to drop." : "Within normal luck.";
    return `<h3>Luck</h3><ul class="pd-list"><li>${g ? "Save %" : "Shooting %"} <b>${pctTxt(l.pct)}</b> this season,
      ${pctTxt(l.usual_pct)} usual: ${say}${pts}.</li><li>${verdictTxt}</li></ul>`;
  }

  // Ice time per game, skaters: last 7 days (shift charts) or this season,
  // against the season or preseason -- always near the top of the card
  const mmss = (s) => (s == null ? "–" : (() => { const t = Math.round(s); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; })());
  function toiTile(p) {
    if (p.position === "G") return null;
    const r = p.role || {};
    const now = r.recent_toi ?? p.toi_pg_obs;
    if (now == null) return null;
    const vs = r.recent_toi != null ? (r.prior_toi ?? p.toi_pg_obs) : p.toi_pg_prior;
    const d = vs != null ? now - vs : null;
    const sub = (r.recent_toi != null ? "last 7 days" : "this season")
      + (vs != null ? `, ${r.recent_toi != null ? "before" : "preseason"} ${mmss(vs)}` : "")
      + (r.recent_pp_toi != null ? `; PP ${mmss(r.recent_pp_toi)}` : "")
      + (r.pp_share != null ? ` (${Math.round(r.pp_share * 100)}% of team PP)` : "");
    const val = `${mmss(now)}${d != null && Math.abs(d) >= 30 ? ` <span class="${d > 0 ? "pos" : "neg"}">${d > 0 ? "+" : "−"}${mmss(Math.abs(d))}</span>` : ""}`;
    return ["Ice time", val, sub];
  }

  // Injured: when the trade tools expect him back, and your own date
  // (e.g. "out about 12 weeks" from the news) -- PUT /api/inseason/injury-return
  function injuryBlock(p) {
    const i = p.injured;
    if (!i) return "";
    const how = i.yours ? "your date" : `an estimate from his ${i.tag ? `${esc(i.tag)} ` : ""}tag; change it here`;
    const owner = i.owner ? ` on ${esc(i.owner.replace(/\.$/, ""))}` : "";
    const head = i.back
      ? `<p><b>Injured</b>${owner}. Trades and takes count him from <b>${md(i.back)}</b>
        <span class="muted">(${how})</span>: nothing before that, every game after.</p>`
      : `<p><b>Listed ${esc(i.tag)}</b>${owner}, but not on IR, so trades count him as healthy.
        If he's out longer (e.g. weeks from the news), set when he's back.</p>`;
    return `<div class="pd-injury" data-pid="${p.player_id}">${head}
      <div class="pd-injury-set"><label>Expected back <input type="date" value="${esc(i.back || "")}"></label>
        <button type="button" class="pd-back-save">Save date</button>
        ${i.yours ? '<button type="button" class="pd-back-clear quiet">Use the estimate</button>' : ""}
        <span class="muted pd-back-msg" role="status"></span></div></div>`;
  }
  $("pd-body").addEventListener("click", async (e) => {
    const save = e.target.closest(".pd-back-save"), clear = e.target.closest(".pd-back-clear");
    if (!save && !clear) return;
    const box = e.target.closest(".pd-injury");
    const date = clear ? null : box.querySelector("input[type=date]").value;
    if (save && !date) { box.querySelector(".pd-back-msg").textContent = "Pick a date first."; return; }
    try {
      await api("/api/inseason/injury-return", { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ player_id: Number(box.dataset.pid), date }) });
      open(box.dataset.pid);
      window.insKit.reload?.();
    } catch (err) { box.querySelector(".pd-back-msg").textContent = err.message; }
  });

  // Projection sandbox: set his PP / even-strength minutes and see what the
  // projection does (GET /player/{id}/whatif, sandbox.py)
  const toSec = (t) => { const m = String(t).trim().match(/^(\d+)(?::(\d{1,2}))?$/); return m ? Number(m[1]) * 60 + Number(m[2] || 0) : null; };
  let wiPlayer = null;
  async function whatif(p, pp, ev) {
    const el = document.getElementById("pd-whatif");
    if (!el) return;
    wiPlayer = p;
    const qs = new URLSearchParams({ league: p.league, start: p.start });
    if (pp != null) qs.set("pp", pp);
    if (ev != null) qs.set("ev", ev);
    try {
      const w = await api(`/api/inseason/player/${p.player_id}/whatif?${qs}`);
      if (wiPlayer !== p) return;
      const btn = (x) => `<button type="button" class="wi-preset quiet" data-kind="${x.kind}" data-sec="${Math.round(x.sec)}">${esc(x.label)} <span class="muted">${mmss(x.sec)}</span></button>`;
      const d = w.diff;
      el.innerHTML = `<h3>What if</h3>
        <p class="muted">Give him different minutes and the projection follows, from his own scoring rate per minute
          (the league's PP rate if he's barely played on the power play). Buttons are what each line and PP unit on
          ${esc(p.team)} has played the last 7 days.</p>
        <form class="wi-form">
          <label class="field"><span>PP a game</span><input name="pp" inputmode="numeric" value="${mmss(w.new.pp)}"></label>
          <label class="field"><span>Even strength a game</span><input name="ev" inputmode="numeric" value="${mmss(w.new.ev)}"></label>
          <button type="submit">Try it</button>
          <button type="button" class="wi-reset quiet">Back to his expected minutes</button>
        </form>
        <div class="wi-presets">${w.presets.filter((x) => x.kind === "pp").map(btn).join("")}</div>
        <div class="wi-presets">${w.presets.filter((x) => x.kind === "ev").map(btn).join("")}</div>
        <p class="wi-result">At ${mmss(w.new.pp)} PP + ${mmss(w.new.ev)} even strength:
          <b>${num(w.new.per_game)}</b> ${esc(w.unit)} a game
          (<span class="${cls(d.per_game)}">${signed(d.per_game, 2)}</span> vs his expected
          ${mmss(w.current.pp)} + ${mmss(w.current.ev)}), <span class="${cls(d.ros)}">${signed(d.ros, 0)}</span> ${esc(w.unit)}
          over ${w.games_left} games left (playoff games weighted as in Playing for).
          <span class="muted">Season: ${mmss(w.season.pp)} PP + ${mmss(w.season.ev)} even strength.</span></p>`;
    } catch (e) {
      el.innerHTML = `<p class="muted">What if: ${esc(e.message)}</p>`;
    }
  }
  $("pd-body").addEventListener("submit", (e) => {
    if (!e.target.closest(".wi-form")) return;
    e.preventDefault();
    const f = e.target;
    const pp = toSec(f.pp.value), ev = toSec(f.ev.value);
    if (pp == null || ev == null) { f.querySelector("button[type=submit]").textContent = "Use m:ss"; return; }
    whatif(wiPlayer, pp, ev);
  });
  $("pd-body").addEventListener("click", (e) => {
    const b = e.target.closest(".wi-preset, .wi-reset");
    if (!b || !wiPlayer) return;
    const f = document.querySelector(".wi-form");
    if (b.classList.contains("wi-reset")) { whatif(wiPlayer); return; }
    const sec = Number(b.dataset.sec);
    const pp = b.dataset.kind === "pp" ? sec : toSec(f.pp.value);
    const ev = b.dataset.kind === "ev" ? sec : toSec(f.ev.value);
    whatif(wiPlayer, pp, ev);
  });

  // Advanced stats, season to date (advanced.py)
  function advBlock(p) {
    const a = p.adv, x = p.xg;
    if (!a && !x) return "";
    const pc = (x, d = 1) => (x == null ? "–" : `${(x * 100).toFixed(d)}%`);
    const n1 = (x) => (x == null ? "–" : Number(x).toFixed(1));
    const mm = mmss;
    let rows = [];
    if (p.position === "G") {
      if (!a) return "";
      rows = [["Quality starts", a.quality_starts == null ? "–" : `${a.quality_starts} of ${a.gs}`, `${pc(a.qs_pct, 0)} (about 53% is average)`],
        ["Shots against / 60", n1(a.shots_against_per60), "how busy he is"],
        ["Team goals for", n1(a.goals_for_avg), "a game in his starts (wins)"]];
    } else {
      if (a) {
      const rel = a.sat_rel == null ? "" : ` (${a.sat_rel >= 0 ? "+" : "−"}${Math.abs(a.sat_rel * 100).toFixed(1)} vs team without him)`;
      rows = [["Corsi (shot attempts) %", pc(a.sat_pct), `at 5v5${rel}`],
        ["Offensive-zone starts", pc(a.oz_start_pct, 0), "of his offensive + defensive zone starts at 5v5"],
        ["Shots / 60", n1(a.ishots_per60), `his own at 5v5; ${n1(a.isat_per60)} attempts`],
        ["5v5 points / 60", a.points_per60_5v5 == null ? "–" : Number(a.points_per60_5v5).toFixed(2), `${mm(a.toi_5v5_pg)} a game at 5v5`],
        ["On-ice shooting %", pc(a.onice_sh_pct), "5v5, everyone's shots with him on"],
        ["PDO", a.pdo == null ? "–" : Number(a.pdo).toFixed(3), "on-ice SH% + SV%; 1.000 is normal, far off it is luck"]];
      }
      if (x) {
        const diff = x.goals - x.ixg;
        rows.push(["Expected goals (xG)", `${num(x.ixg, 1)}`,
          `${x.goals} goals: ${Math.abs(diff) < 0.5 ? "right on" : `${diff > 0 ? "+" : "−"}${num(Math.abs(diff), 1)} ${diff > 0 ? "above" : "below"}`} what his chances usually produce`]);
        if (x.sog) rows.push(["xG per shot on goal", pc(x.ixg / x.sog), `quality of his looks (${x.sog} shots on goal, ${x.attempts} unblocked attempts)`]);
      }
    }
    return `<h3>Advanced</h3><div class="scroll"><table class="pd-adv"><tbody>${rows.map(([l, v, s]) =>
      `<tr><th scope="row">${l}</th><td><b>${v}</b></td><td class="muted">${esc(s)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // What the projection uses beyond the season blend (deploy.py, model.py)
  function inputs(p) {
    const i = p.inputs || {};
    const rows = [];
    const pc = (x) => `${(x * 100).toFixed(1)}%`;
    if (i.sh_pct && i.sh_pct.season != null) {
      rows.push(`Goals = shots x shooting %. Shooting % used: <b>${pc(i.sh_pct.blended)}</b>
        (${pc(i.sh_pct.season)} this season, ${pc(i.sh_pct.prior)} projected${i.sh_pct.xg_prior != null
          ? `, started from ${pc(i.sh_pct.xg_prior)} after mixing in the quality of his shots this season (xG ${pc(p.xg.quality)} a shot on goal)` : ""}),
        so a hot or cold finishing run counts for little until it lasts.`);
    }
    const o = i.onice;
    if (o) {
      const who = o.mates && o.mates.length
        ? ` (mostly ${o.mates.slice(0, 3).map((m) => `<button type="button" class="plink" data-pid="${m.id}">${esc(m.name)}</button>`).join(", ")})`
        : "";
      const base = o.basis === "linemates"
        ? `The players he's been out with${who} usually shoot <b>${pc(o.linemate_baseline ?? o.baseline)}</b> (career, at 5v5 levels; league ${pc(o.league)}).`
        : `No linemate data yet, so it's compared with the league average, ${pc(o.league)}.`;
      const h = o.history;
      const hist = h && h.weight > 0.01
        ? ` His own record the last ${h.seasons.length} season${h.seasons.length === 1 ? "" : "s"}: on-ice ${h.seasons.map((x) => pc(x.pct)).join(", ")}
           (${Number(h.ratio).toFixed(2)}x league), which counts ${Math.round(h.weight * 100)}%, so the bar is <b>${pc(o.baseline)}</b>.`
        : "";
      rows.push(`Assists: linemates shoot <b>${pc(o.pct)}</b> at 5v5 with him on the ice. ${base}${hist}
        The gap mostly doesn't last, so it's counted as ${pc(o.regressed)}: ${o.assists_5v5} assists at 5v5 are worth
        ${Number(o.expected_5v5).toFixed(1)}, moving his projection <span class="${cls(o.value_delta)}">${signed(o.value_delta, 2)}</span> ${esc(p.unit)} a game.`
        + (o.shots_basis === "tracked"
          ? ` (Based on ${Math.round(o.shots)} on-ice shots, at his real ${Number(o.shots_per60).toFixed(1)} a 60.)`
          : ` (Not enough tracked shifts yet, so on-ice shots assume a league-typical ${Number(o.shots_per60).toFixed(0)} a 60.)`));
    }
    const few = (st) => st.sec_without < 1800;
    const split = (st) => {
      const f = `<button type="button" class="plink" data-pid="${st.id}">${esc(st.name)}</button>`;
      return `${f} (${Math.round(st.share * 100)}% of his 5v5 time${st.out ? ", <b>out</b>" : ""}):
        ${Number(st.xgf60_with).toFixed(2)} xG a 60 with him, ${Number(st.xgf60_without).toFixed(2)} without
        (${Math.round(st.sec_without / 60)} minutes apart${few(st) ? ", too few to say much" : ""})`;
    };
    const stars = (i.stars || []).filter((st) => st.xgf60_with != null && st.xgf60_without != null);
    if (stars.length) {
      rows.push(`Key forwards: ${stars.map(split).join("; ")}.`);
    }
    const cut = i.star_cut;
    if (cut) {
      rows.push(`<b>${cut.out.map(esc).join(" and ")} ${cut.out.length > 1 ? "are" : "is"} out</b>, so his 5v5 chances are counted at
        ${Math.round(cut.factor * 100)}% of usual, moving his projection <span class="${cls(cut.value_delta)}">${signed(cut.value_delta, 2)}</span>
        ${esc(p.unit)} a game until ${cut.out.length > 1 ? "they're" : "he's"} back.`);
    }
    const x = i.onice_xg;
    if (x && x.xgf_pct != null && x.minutes >= 60) {
      rows.push(`At 5v5 with him on the ice (${Math.round(x.minutes)} tracked minutes): his team gets <b>${pc(x.xgf_pct)}</b>
        of the expected goals (${Number(x.xgf60).toFixed(2)} for, ${Number(x.xga60).toFixed(2)} against a 60),
        and goals have gone ${x.gf}–${x.ga}.`);
    }
    const pt = i.prior_toi;
    if (pt) {
      const f = (x) => `${x >= 1 ? "+" : "−"}${Math.round(Math.abs(x - 1) * 100)}%`;
      rows.push(`Preseason projection assumed even strength <b>${mmss(pt.prior_ev)}</b>${pt.prior_pp ? `, PP <b>${mmss(pt.prior_pp)}</b>` : ""} a game;
        this season he's at ${mmss(pt.season_ev)}${pt.prior_pp ? ` and ${mmss(pt.season_pp)}` : ""} (${f(pt.ev)}${pt.prior_pp ? `, PP ${f(pt.pp)}` : ""}),
        so the preseason side of the blend is put on this season's ice time first.`);
    }
    const d = i.deploy;
    if (d) {
      const f = (x) => `${x >= 1 ? "+" : "−"}${Math.round(Math.abs(x - 1) * 100)}%`;
      const mm = mmss;
      const big = Math.abs(d.pp - 1) >= 0.05 || Math.abs(d.ev - 1) >= 0.05;
      rows.push(`Ice time from here: PP <b>${mm(d.exp_pp)}</b> a game (season ${mm(d.season_pp)}, ${f(d.pp)}),
        even strength <b>${mm(d.exp_ev)}</b> (season ${mm(d.season_ev)}, ${f(d.ev)}).`
        + (big ? ` That moves his projection <span class="${cls(d.value_delta)}">${signed(d.value_delta, 2)}</span> ${esc(p.unit)} a game.` : ""));
    }
    const g = i.gsax;
    if (g) {
      const sv3 = (v) => Number(v).toFixed(3).replace(/^0/, "");
      rows.push(`Save %: <b>${sv3(g.sv)}</b> on ${g.sog} shots on goal; the shots he faced were worth ${sv3(g.xsv)}
        (league ${sv3(g.league_xsv)}), so he's <span class="${cls(g.gsax)}">${signed(g.gsax, 1)}</span> goals saved above expected.
        From here: his team's shot quality is worth <b>${sv3(g.team_xsv)}</b>, and his own skill counts as
        ${signed(g.skill * 100, 2)} points (preseason ${signed(g.prior_skill * 100, 2)}), for <b>${sv3(g.save_pct)}</b> on the official scale
        (a plain blend of his save % would say ${sv3(g.blend_save_pct)}).`);
    }
    const tr = i.trend;
    if (tr && tr.series && tr.series.length >= 2) {
      const ser = tr.series.map(([l, v]) => `${esc(l)} ${Number(v).toFixed(2)}`).join(" → ");
      const note = tr.state === "declining"
        ? ` <b class="neg">Declining</b>: down two seasons running at ${Math.floor(tr.age)}. The projection still carries some of his
           older seasons, so lean below it for keepers and trades.`
        : tr.state === "rising"
        ? ` <b class="pos">Rising</b>: up two seasons running at ${Math.floor(tr.age)}; the projection may be a step behind.`
        : "";
      rows.push(`Points a game by season: ${ser}.${note}`);
    }
    const sr = i.starts_recent;
    if (sr) {
      rows.push(`Starts: ${sr.starts} of his team's last ${sr.games}, against a season pace of ${pc(sr.before)};
        mixed in, he's counted for <b>${pc(sr.after)}</b> of games from here.`);
    }
    const wn = i.wins;
    if (wn) {
      rows.push(`Wins: ${wn.actual} in ${wn.starts} starts; his team's scoring (${Number(wn.team_gf).toFixed(2)}x league) and his goals
        against (${Number(wn.ga_rel).toFixed(2)}x) are worth <b>${Number(wn.deserved).toFixed(1)}</b>, so that's what counts:
        ${Number(wn.after).toFixed(2)} wins a start from here (actual wins would say ${Number(wn.before).toFixed(2)}).
        Each game also moves with the opponent.`);
    }
    if (i.b2b && i.b2b.length) {
      rows.push(`Back-to-backs in the next two weeks change his start chance: ${i.b2b.map((b) =>
        `${md(b.date)} ${Math.round(b.share * 100)}%`).join(", ")} (usually ${Math.round(p.start_share * 100)}%).`);
    }
    return rows.length ? `<h3>What the projection uses</h3><ul class="pd-list">${rows.map((x) => `<li>${x}</li>`).join("")}</ul>` : "";
  }

  // Weekly bars: one series (fantasy points per Mon-Sun week). Skaters also
  // get a tick per bar at preseason pace x games that week.
  function chart(g) {
    const W = Math.max(300, Math.min(700, ($("pd-body").clientWidth || 640) - 36)), H = 230, L = 30, R = 6, T = 18, B = 36;
    const wk = g.weeks, pace = (w) => (g.goalie ? null : g.pre_per_game * w.games);
    const vals = wk.flatMap((w) => [w.value, pace(w) ?? 0]);
    const hi = Math.max(1, ...vals), lo = Math.min(0, ...vals);
    const step = (W - L - R) / wk.length, bw = Math.min(56, step - 2);
    const y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
    const few = step >= 38, best = Math.max(...wk.map((w) => w.value));
    const ticks = [lo, (lo + hi) / 2, hi].map((v) =>
      `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text class="ax" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${Math.round(v)}</text>`).join("");
    const bars = wk.map((w, i) => {
      const x = L + i * step + (step - bw) / 2, top = Math.min(y(w.value), y(0)), h = Math.abs(y(w.value) - y(0));
      const r = Math.min(4, h), up = w.value >= 0;
      const d = h < 0.5 ? "" : up
        ? `M${x},${y(0)}V${top + r}a${r},${r} 0 0 1 ${r},${-r}H${x + bw - r}a${r},${r} 0 0 1 ${r},${r}V${y(0)}Z`
        : `M${x},${y(0)}V${top + h - r}a${r},${r} 0 0 0 ${r},${r}H${x + bw - r}a${r},${r} 0 0 0 ${r},${-r}V${y(0)}Z`;
      const label = w.games && (few || i === wk.length - 1 || w.value === best)
        ? `<text class="val" x="${x + bw / 2}" y="${up ? top - 5 : top + h + 13}" text-anchor="middle">${num(w.value, 1)}</text>` : "";
      const p = pace(w);
      return `<g class="wk" tabindex="0" data-i="${i}"><rect class="hit" x="${L + i * step}" y="${T}" width="${step}" height="${H - T - B}"/>
        ${d ? `<path class="bar" d="${d}"/>` : ""}${p != null && w.games ? `<line class="pace" x1="${x + 1}" x2="${x + bw - 1}" y1="${y(p)}" y2="${y(p)}"/>` : ""}${label}
        <text class="ax" x="${x + bw / 2}" y="${H - B + 15}" text-anchor="middle">${md(w.week)}</text>
        <text class="ax" x="${x + bw / 2}" y="${H - B + 29}" text-anchor="middle">${w.games} gm</text></g>`;
    }).join("");
    return `<div class="pd-legend"><span><i class="k-bar"></i>Fantasy points per week (Mon–Sun)</span>${
      g.goalie ? "" : '<span><i class="k-pace"></i>Preseason pace for the games he played</span>'}</div>
      <div class="pd-chart"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Fantasy points per week">${ticks}
        <line class="zero" x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}"/>${bars}</svg></div>
      <p class="pd-tip muted">Tap or hover a week for details.</p>`;
  }

  function drawGames(g) {
    const el = $("pd-games");
    if (g.error || !g.games.length) {
      el.innerHTML = `<p class="hint">${esc(g.error || "No games played yet this season.")}</p>`;
      return;
    }
    const keys = Object.keys(g.games[0].stats).filter((k) => LABELS[k]);
    const toi = !g.goalie && g.games.some((x) => x.toi != null);
    el.innerHTML = `<h3>Weekly performance</h3>${chart(g)}<h3>Game log</h3>
      <div class="scroll"><table class="pd-stats"><thead><tr><th class="l">Date</th><th class="l">Opp</th>${toi ? "<th>TOI</th>" : ""}${keys.map((k) => `<th>${LABELS[k]}</th>`).join("")}<th>${esc(g.unit)}</th></tr></thead>
      <tbody>${g.games.slice().reverse().map((x) => `<tr><td class="l">${md(x.date)}</td><td class="l">${x.home ? "" : "@"}${esc(x.opp || "")}</td>${
        toi ? `<td>${mmss(x.toi)}</td>` : ""}${keys.map((k) => `<td>${Math.round(x.stats[k])}</td>`).join("")}<td><b>${num(x.value, 1)}</b></td></tr>`).join("")}</tbody></table></div>`;
    const tip = el.querySelector(".pd-tip");
    const show = (node) => {
      const w = g.weeks[+node.dataset.i];
      tip.textContent = "";
      const b = document.createElement("b");
      b.textContent = `${num(w.value, 1)} ${g.unit}`;
      const pace = g.goalie ? "" : ` · pace ${num(g.pre_per_game * w.games, 1)}`;
      tip.append(b, ` week of ${md(w.week)} · ${w.games} game${w.games === 1 ? "" : "s"}${pace}`,
        document.createElement("br"),
        keys.filter((k) => w.stats[k]).map((k) => `${Math.round(w.stats[k])} ${LABELS[k]}`).join(" · ") || "did not play");
      tip.classList.remove("muted");
    };
    el.querySelectorAll(".wk").forEach((n) => {
      ["pointerenter", "focus", "click"].forEach((ev) => n.addEventListener(ev, () => show(n)));
    });
  }
})();
