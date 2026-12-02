/* ============================================================
   回声 — 主程序（v2.2）
   页面：议题广场 / 议题阅读 / 判断会话 / 反馈 / 辩论擂台 / 辩论房间 /
        数据统计 / 我的 / 登录注册 / 议题管理（仅管理员）
   ============================================================ */
(function () {
  "use strict";

  const S = {
    user: API.store.user,
    unread: 0,
    lobbyTimer: null,
    debateTimer: null,
    bellTimer: null,
    debatesTopic: "",
    debatesStance: "",
  };

  const DOMAIN_NAMES = { ai: "AI 与治理", tech: "科技与知识", society: "社会与规则", daily: "日常与校园" };
  const INTENSITY_NAMES = { gentle: "温和", balanced: "平衡", sharp: "犀利" };
  const CERTAINTY_NAMES = {
    more_certain: "更笃定自身立场",
    no_change: "没什么变化",
    understand_other: "更能理解对方立场",
  };
  const STATE_META = {
    initial_judgment: { name: "初始判断", desc: "选择立场，可补充理由" },
    reason_clarification: { name: "理由澄清", desc: "请回答 Agent 针对你理由的澄清问题" },
    counter_argument: { name: "反方挑战", desc: "请回应 Agent 提出的反对理由" },
    condition_change: { name: "条件变化", desc: "假设条件变化，请考虑是否调整立场" },
    rejudgment: { name: "重新判断", desc: "请重新选择立场；若明确立场不变，需选择支持程度的变化" },
    feedback: { name: "群体反馈", desc: "查看全体用户的判断统计" },
    done: { name: "已完成", desc: "本会话已完成" },
  };

  /* ---------------- 工具 ---------------- */
  const esc = (s) =>
    String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const $app = () => document.getElementById("app");

  function toast(msg, type) {
    const wrap = document.getElementById("toast-wrap");
    const t = document.createElement("div");
    t.className = "toast" + (type ? " " + type : "");
    t.textContent = msg;
    wrap.appendChild(t);
    setTimeout(() => { t.style.opacity = "0"; t.style.transition = "opacity .3s"; }, 3600);
    setTimeout(() => t.remove(), 4000);
  }

  function modal(html) {
    const root = document.getElementById("modal-root");
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.innerHTML = `<div class="modal">${html}</div>`;
    mask.addEventListener("click", (e) => { if (e.target === mask) mask.remove(); });
    root.appendChild(mask);
    return mask;
  }

  function confirmModal(title, text, okLabel, onOk, danger) {
    const mask = modal(`
      <h3 style="margin:0 0 10px">${esc(title)}</h3>
      <p class="muted" style="margin:0 0 20px">${esc(text)}</p>
      <div style="display:flex;gap:10px;justify-content:flex-end">
        <button class="btn btn-ghost" data-x="cancel">再想想</button>
        <button class="btn ${danger ? "btn-danger" : "btn-primary"}" data-x="ok">${esc(okLabel)}</button>
      </div>`);
    mask.querySelector('[data-x="cancel"]').onclick = () => mask.remove();
    mask.querySelector('[data-x="ok"]').onclick = async () => {
      try { await onOk(); mask.remove(); } catch (e) { toast(e.message, "err"); }
    };
  }

  // 每项授权独立询问；关闭、拒绝或失败均不视为同意。
  async function ensureConsent(item, title, text) {
    const routeHash = location.hash;
    const settings = await API.settings();
    if (location.hash !== routeHash) return false;
    if (settings[item]) return true;
    return new Promise((resolve) => {
      const previousFocus = document.activeElement;
      const mask = modal(`
        <h3 id="consent-title" style="margin:0 0 10px">${esc(title)}</h3>
        <p id="consent-description" class="muted" style="margin:0 0 20px">${esc(text)}</p>
        <p data-error role="alert" hidden></p>
        <div style="display:flex;gap:10px;justify-content:flex-end">
          <button class="btn btn-ghost" data-x="cancel">暂不开启</button>
          <button class="btn btn-primary" data-x="ok">同意开启</button>
        </div>`);
      const dialog = mask.querySelector('.modal');
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
      dialog.setAttribute('aria-labelledby', 'consent-title');
      dialog.setAttribute('aria-describedby', 'consent-description');
      const cancel = mask.querySelector('[data-x="cancel"]');
      const ok = mask.querySelector('[data-x="ok"]');
      let busy = false;
      let settled = false;
      const finish = (accepted) => {
        if (settled) return;
        settled = true;
        window.removeEventListener('hashchange', onNavigate);
        mask.remove();
        if (previousFocus?.isConnected) previousFocus.focus();
        resolve(accepted);
      };
      const onNavigate = () => finish(false);
      window.addEventListener('hashchange', onNavigate);
      // Capture prevents the generic modal backdrop handler from orphaning this promise.
      mask.addEventListener('click', (event) => {
        if (event.target !== mask) return;
        event.stopImmediatePropagation();
        if (!busy) finish(false);
      }, true);
      mask.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          if (!busy) finish(false);
        }
        if (event.key === 'Tab') {
          event.preventDefault();
          if (!busy) (document.activeElement === cancel ? ok : cancel).focus();
        }
      });
      cancel.onclick = () => { if (!busy) finish(false); };
      ok.onclick = async () => {
        if (busy || settled) return;
        busy = true;
        cancel.disabled = ok.disabled = true;
        const error = mask.querySelector('[data-error]');
        error.hidden = true;
        try {
          await API.patchSettings({ [item]: true });
          if (!settled) { toast('已开启', 'ok'); finish(true); }
        } catch (e) {
          if (settled) return;
          if (e.status === 401) { finish(false); handleErr(e); return; }
          error.textContent = e.message || '保存失败，请重试或暂不开启。';
          error.hidden = false;
        } finally {
          busy = false;
          cancel.disabled = ok.disabled = false;
          if (!settled) ok.focus();
        }
      };
      cancel.focus();
    });
  }

  function fmtTime(iso) {
    if (!iso) return "";
    // SQLite may return UTC timestamps without a timezone suffix.
    const utcIso = iso.replace(/(T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)$/, "$1Z");
    const utcPlus8Hours = 8 * 60 * 60 * 1000;
    const d = new Date(Date.parse(utcIso) + utcPlus8Hours);
    if (isNaN(d)) return "";
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getUTCMonth() + 1}/${d.getUTCDate()} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
  }

  function optionOf(topic, key) {
    return (topic && topic.options || []).find((o) => o.key === key) || null;
  }
  function stanceLabel(topic, key) {
    const o = optionOf(topic, key);
    return o ? o.label : key === "undecided" ? "暂不判断" : key || "";
  }
  function stanceChip(topic, key, label = "") {
    if (!key) return `<span class="chip">未表态</span>`;
    const cls = key === "support" ? "chip-support" : key === "oppose" ? "chip-oppose" : "chip-violet";
    return `<span class="chip ${cls}">${esc(label || stanceLabel(topic, key))}</span>`;
  }

  function stopTimers() {
    if (S.lobbyTimer) { clearInterval(S.lobbyTimer); S.lobbyTimer = null; }
    if (S.debateTimer) { clearInterval(S.debateTimer); S.debateTimer = null; }
  }

  function handleErr(e) {
    if (e && e.status === 401) {
      S.user = null; API.store.user = null;
      toast("请先登录", "err");
      location.hash = "#/auth";
      renderNav();
    } else {
      toast((e && e.message) || "出错了", "err");
    }
  }

  function requireAuth(message) {
    if (!S.user) {
      toast(message || "请先登录后再参与", "err");
      location.hash = "#/auth";
      return false;
    }
    return true;
  }

  /* ---------------- 顶栏 ---------------- */
  function renderNav() {
    const nav = document.getElementById("nav");
    const base = (location.hash || "#/").slice(2).split("/")[0];
    const items = [];
    if (S.user) {
      items.push(
        ["", "议题广场", "home"],
        ["debates", "辩论擂台", "debates"],
        ["stats", "数据统计", "stats"],
      );
      items.push(["me", "我的", "me"]);
    }
    nav.innerHTML = items
      .map(([path, label]) =>
        `<a class="nav-link ${base === path ? "active" : ""}" href="#/${path}">${label}</a>`)
      .join("");

    const right = document.getElementById("nav-right");
    if (S.user) {
      right.innerHTML = `
        <button class="bell" id="bell" title="消息提醒">🔔${S.unread > 0 ? `<span class="dot">${S.unread > 99 ? "99+" : S.unread}</span>` : ""}</button>
        <a class="user-chip" href="#/me" title="我的">
          <span class="avatar">${esc((S.user.nickname || S.user.username || "?").slice(0, 1))}</span>
          <span class="name">${esc(S.user.nickname || S.user.username)}</span>
          ${S.user.is_admin ? '<span class="badge-admin">管理员</span>' : ""}
        </a>`;
      document.getElementById("bell").onclick = () => { location.hash = "#/me"; };
    } else {
      right.innerHTML = `<a class="btn btn-primary btn-sm" href="#/auth">登录 / 注册</a>`;
    }
  }

  function startBellPolling() {
    if (S.bellTimer) clearInterval(S.bellTimer);
    S.bellTimer = setInterval(async () => {
      if (!S.user) return;
      try {
        const d = await API.notifications();
        if (d.unread !== S.unread) { S.unread = d.unread; renderNav(); }
      } catch { /* 静默 */ }
    }, 20000);
  }

  /* ---------------- 路由 ---------------- */
  function route() {
    stopTimers();
    const hash = location.hash || "#/";
    const parts = hash.replace(/^#\//, "").split("/");
    const base = parts[0] || "";
    const sub = parts[1] || "";
    document.body.dataset.theme = themeFor(base, sub);
    if (!S.user && base !== "auth") {
      if (base !== "") location.hash = "#/auth";
      pageAuth();
      renderNav();
      window.scrollTo(0, 0);
      return;
    }
    const pages = {
      "": pageHome,
      topic: () => pageTopic(parts[1]),
      session: () => pageSession(parts[1]),
      debates: pageDebates,
      debate: () => pageDebate(parts[1]),
      stats: () => (sub ? pageStatsSub(sub) : pageStats()),
      me: () => (sub ? pageMeSub(sub) : pageMe()),
      auth: pageAuth,
      admin: () => (sub ? pageAdminSub(sub) : pageAdmin()),
    };
    (pages[base] || pageHome)().catch(handleErr);
    renderNav();
    window.scrollTo(0, 0);
  }

  /* 主页用氛围感主背景，跳转子页用轻柔留白背景（*-soft）；
     topic/session 是议题广场的跳转页，沿用默认枝叶图背景 */
  function themeFor(base, sub) {
    if (base === "debate") return "river-soft";
    if (base === "debates") return "river";
    if (base === "stats") return sub ? "teal-soft" : "teal";
    if (base === "me") return sub ? "amber-soft" : "amber";
    if (base === "admin") return sub ? "amber-soft" : "amber";
    if (base === "") return "garden";
    return "";
  }

  /* ================= 首页 · 议题广场 ================= */
  async function pageHome() {
    const topics = await API.topics();
    $app().innerHTML = `
      <div class="page-head display">
        <h2 class="page-title display">初萌新绿</h2>
      </div>
      <div class="topic-grid">
        ${topics.map((t) => topicCardHtml(t)).join("")}
      </div>
      <div class="notice blue" style="margin-top:26px">
        全部议题为课程演示情境；标注「待核实」的来源尚未经人工核验。
      </div>`;
    document.querySelectorAll(".topic-card").forEach((card) => {
      card.onclick = () => { location.hash = `#/topic/${card.dataset.id}`; };
    });
  }

  function topicCardHtml(t) {
    const participated = t.participated
      ? '<span class="chip chip-gold">已参与判断</span>' : "";
    return `
      <div class="topic-card" data-id="${esc(t.id)}">
        <div class="domain">${esc(DOMAIN_NAMES[t.domain] || t.domain)}</div>
        <h3>${esc(t.title)}</h3>
        <div class="summary">${esc(t.summary)}</div>
        <div class="meta">
          <span class="chip chip-violet">${(t.options || []).map((o) => esc(o.label)).join(" / ")}</span>
          ${typeof t.participants === "number" ? `<span class="chip">${t.participants} 人已判断</span>` : ""}
          ${participated}
        </div>
      </div>`;
  }

  /* ================= 议题阅读 ================= */
  async function pageTopic(id) {
    const t = await API.topic(id);
    let wall = [];
    try { wall = await API.topicOpinions(id); } catch { /* 忽略 */ }
    const verificationLabels = new Map([
      ['verified', '已核验'], ['pending', '待核实'], ['disputed', '有争议'],
      ['unverifiable', '不可核验'], ['not_applicable', '不适用'],
    ]);
    const factChip = (f) => `<span class="src-chip claim-verification ${f.verification === 'verified' ? 'src-ok' : 'src-unknown'}">事实核验：${verificationLabels.get(f.verification) || '未标注'}</span>`;

    $app().innerHTML = `
      <div class="read-wrap">
        <div class="read-head">
          <h1>${esc(t.title)}</h1>
        </div>

        <div class="layer">
          <div class="layer-tag">情境与背景</div>
          <div class="prose">${esc(t.context)}</div>
        </div>

        <div class="layer">
          <div class="layer-tag">可核实的事实</div>
          ${(t.facts || []).map((f, i) => {
            const srcs = (f.source_ids || [])
              .map((sid) => (t.sources || []).find((s) => s.id === sid))
              .filter(Boolean);
            return `<div class="fact-item">
              <span class="no">${i + 1}</span>
              <div>${esc(f.text)}${factChip(f)}${srcs
                .map((s) => ` <a class="src-chip" href="${esc(s.url)}" target="_blank" rel="noopener">来源：${esc((s.title || '查看来源').slice(0, 18))}</a>`)
                .join("")}</div>
            </div>`;
          }).join("")}
        </div>

        <div class="layer">
          <div class="layer-tag">不同观点</div>
          ${(t.opinions || []).map((o) => `
            <div class="voice-card"><b>${esc(o.label)}</b><p>${esc(o.text)}</p></div>`).join("")}
        </div>

        ${(t.hypotheses || []).length ? `
        <div class="layer">
          <div class="layer-tag">尚待核实的问题</div>
          ${(t.hypotheses || []).map((h) => `
            <div class="hypo-item">${esc(h.text)}<div class="note">※ ${esc(h.note || "待核实")}</div></div>`).join("")}
        </div>` : ""}

        ${(t.stakeholders || []).length ? `
        <div class="layer">
          <div class="layer-tag">利益相关方</div>
          <table class="stake-table">
            ${(t.stakeholders || []).map((s) => `<tr><td>${esc(s.role)}</td><td>${esc(s.interest)}</td></tr>`).join("")}
          </table>
        </div>` : ""}

        <div class="layer">
          <div class="layer-tag">选择你的立场</div>
          <p class="muted">请选择立场，也可以暂不判断；理由可留空。</p>
          <div class="stance-stage" id="stance-stage">${stanceStageHtml(t, "", true)}</div>
          <div id="reason-box" style="display:none">
            <label class="field"><span>你的理由（会被 Agent 认真对待）</span>
              <textarea id="reason-input" maxlength="1000" placeholder="可填写你的理由"></textarea>
            </label>
            <div class="session-controls">
              <button class="btn btn-primary btn-lg" id="btn-start">开始判断</button>
              <span class="faint">强度：
                <select id="intensity-sel" style="width:110px;display:inline-block">
                  <option value="gentle">温和</option>
                  <option value="balanced" selected>平衡</option>
                  <option value="sharp">犀利</option>
                </select>
              </span>
            </div>
          </div>
        </div>

        <div class="layer">
          <div class="layer-tag">观点墙</div>
          <p class="muted">分享与该议题相关的观点（200 字内）。展示昵称，不展示账号。</p>
          <div id="wall-list">
            ${wall.length ? wall.map((o) => wallItemHtml(o)).join("") : '<div class="empty"><div class="glyph">🪶</div>暂无观点。</div>'}
          </div>
          ${S.user ? `
          <div style="display:flex;gap:10px;margin-top:12px">
            <input type="text" id="wall-input" maxlength="200" placeholder="输入观点（200 字内）" />
            <button class="btn btn-primary" id="wall-share">分享</button>
          </div>` : `<p class="faint" style="margin-top:10px">登录后可以分享观点。</p>`}
        </div>
      </div>`;

    // 立场选择
    let picked = "";
    const stage = document.getElementById("stance-stage");
    stage.querySelectorAll(".stance-card").forEach((card) => {
      card.onclick = () => {
        picked = card.dataset.key;
        selectStanceCard(stage, card);
        document.getElementById("reason-box").style.display = "block";
        document.getElementById("reason-input").focus();
      };
    });
    document.getElementById("btn-start").onclick = async () => {
      if (!requireAuth("开始判断前请先登录")) return;
      if (!picked) { toast("请先选择立场", "err"); return; }
      const reason = document.getElementById("reason-input").value.trim();
      try {
        const intensity = document.getElementById("intensity-sel").value;
        const s = await API.createSession(t.id, { intensity });
        await API.judgment(s.id, picked, reason);
        toast("初始判断已提交", "ok");
        location.hash = `#/session/${s.id}`;
      } catch (e) { handleErr(e); }
    };

    // 观点墙
    document.querySelectorAll("[data-like]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          const d = await API.likeOpinion(Number(btn.dataset.like));
          btn.textContent = `♡ ${d.likes}`;
        } catch (e) { toast(e.message, "err"); }
      };
    });
    const shareBtn = document.getElementById("wall-share");
    if (shareBtn) {
      shareBtn.onclick = async () => {
        const input = document.getElementById("wall-input");
        const content = input.value.trim();
        if (!content) { toast("先写点什么吧", "err"); return; }
        try {
          const o = await API.shareOpinion(t.id, content);
          const list = document.getElementById("wall-list");
          if (list.querySelector(".empty")) list.innerHTML = "";
          list.insertAdjacentHTML("afterbegin", wallItemHtml(o));
          input.value = "";
          toast("已分享到观点墙", "ok");
        } catch (e) { handleErr(e); }
      };
    }
  }

  function stanceStageHtml(topic, selected, allowDefer = false) {
    const options = [...(topic.options || [])];
    if (allowDefer && !options.some((option) => option.key === 'undecided')) {
      options.push({ key: 'undecided', label: '暂不判断' });
    }
    return options.map((o) => `
      <button type="button" aria-pressed="${selected === o.key}" class="stance-card ${esc(o.key)} ${selected === o.key ? (o.key === 'support' ? 'selected-support' : o.key === 'oppose' ? 'selected-oppose' : 'selected-defer') : ''}" data-key="${esc(o.key)}">
        <span class="name">${esc(o.label)}</span>
      </button>`).join('');
  }

  function selectStanceCard(stage, card) {
    stage.querySelectorAll('.stance-card').forEach((item) => {
      item.classList.remove('selected-support', 'selected-oppose', 'selected-defer');
      item.setAttribute('aria-pressed', String(item === card));
    });
    card.classList.add(card.dataset.key === 'support' ? 'selected-support' : card.dataset.key === 'oppose' ? 'selected-oppose' : 'selected-defer');
  }

  function wallItemHtml(o) {
    return `
      <div class="voice-card" style="border-left-color:var(--gold)">
        <p style="color:var(--text)">${esc(o.content)}</p>
        <div style="display:flex;justify-content:space-between;margin-top:6px">
          <span class="faint">${esc(o.author_nickname || "匿名用户")} · ${fmtTime(o.created_at)}</span>
          <button class="btn btn-sm btn-ghost" data-like="${o.id}">♡ ${o.likes}</button>
        </div>
      </div>`;
  }

  /* ================= 判断会话 ================= */
  function sessionMessagesHtml(messages) {
    return messages.map((m) => `
      <div class="msg ${m.role === "user" ? "user" : "agent"}">
        <div class="who">${m.role === "user" ? "你" : "助"}</div>
        <div>
          <div class="bubble">${esc(m.content)}</div>
          <div class="stamp">${m.role === "user" ? "你" : "讨论辅助 Agent"}${m.agent_stance_label ? ` · ${esc(m.agent_stance_label)}` : ""} · ${fmtTime(m.created_at)}</div>
        </div>
      </div>`).join("");
  }

  function currentReplyTurn(session) {
    const latest = session.messages?.at(-1);
    return latest?.role === "agent" && latest.state === session.state ? latest.turn : undefined;
  }

  async function pageSession(id, response) {
    const s = response || await API.session(id);
    const t = s.topic;
    const meta = STATE_META[s.state] || { name: s.state, desc: "" };

    const dots = Array.from({ length: s.max_rounds }, (_, i) => {
      const used = i < s.rounds_used;
      const now = i === s.rounds_used && !s.finished_at;
      return `<i class="${used ? "used" : ""} ${now ? "now" : ""}"></i>`;
    }).join("");

    const chat = sessionMessagesHtml(s.messages || []);

    let controls = "";
    if (!s.finished_at) {
      if (s.state === "initial_judgment") {
        controls = `
          <div class="stance-stage" id="re-stage">${stanceStageHtml(t, s.initial_stance, true)}</div>
          <label class="field"><span>你的理由</span><textarea id="reason-input">${esc(s.initial_reason || "")}</textarea></label>
          <button class="btn btn-primary" id="btn-rejudge">提交初始判断</button>`;
      } else if (["reason_clarification", "counter_argument", "condition_change"].includes(s.state)) {
        const turn = currentReplyTurn(s);
        const options = turn?.options || [];
        const branches = turn?.reply_branches || [];
        controls = `
          ${branches.length || options.length ? `
            <div class="session-controls quick-replies" role="group" aria-label="快捷回应">
              ${branches.map(({ claim }, index) => `<button type="button" class="btn" data-reply-branch="${index}" aria-pressed="false">${esc(claim)}</button>`).join("")}
              ${options.map((option, index) => `<button type="button" class="btn" data-reply-index="${index}">${esc(option)}</button>`).join("")}
              <button type="button" class="btn btn-ghost" id="btn-other-reply" aria-expanded="false" aria-controls="chat-compose">其他</button>
            </div>` : ""}
          ${branches.length ? `<fieldset id="reply-reasons" class="reply-reasons" hidden><legend>补充理由（可多选）</legend><div id="reply-reason-list"></div></fieldset>` : ""}
          <div id="chat-compose"${options.length ? " hidden" : ""}>
            <label class="field"><span>${esc(meta.name)}：你的回应</span><textarea id="chat-input" placeholder="输入你的回应"></textarea></label>
            <button type="button" class="btn btn-primary" id="btn-send">发送</button>
          </div>
          <div class="session-controls">
            <button class="btn btn-ghost" id="btn-end">结束讨论，去重新判断</button>
            <button class="btn btn-ghost" id="btn-nojudge">暂不判断</button>
            <span class="intensity-pick">挑战强度：
              <span class="seg" id="intensity-seg">
                ${["gentle", "balanced", "sharp"].map((k) => `
                  <button data-v="${k}" class="${s.intensity === k ? "on" : ""}">${INTENSITY_NAMES[k]}</button>`).join("")}
              </span>
            </span>
          </div>`;
      } else if (s.state === "rejudgment") {
        controls = rejudgmentHtml(s, t);
      } else if (s.state === "feedback" || s.state === "done") {
        controls = `<button class="btn btn-primary" id="btn-finish">查看群体反馈</button>`;
      }
    } else {
      controls = `<div class="notice blue">这场判断已结束。${s.kept ? "记录按你的数据权限保留在「数据统计」里。" : ""}</div>
        <div style="display:flex;gap:10px;margin-top:14px">
          <a class="btn btn-primary" href="#/stats">查看数据统计</a>
          <a class="btn btn-ghost" href="#/">返回议题列表</a>
        </div>`;
    }

    $app().innerHTML = `
      <div class="session-shell">
        <div class="page-head">
          <h2 class="page-title">${esc(t.title)}</h2>
        </div>
        <div class="state-banner">
          <div>
            <div class="step">${esc(meta.name)}</div>
            <div class="desc">${esc(meta.desc)}</div>
          </div>
          ${!s.finished_at && ["reason_clarification", "counter_argument", "condition_change"].includes(s.state)
            ? `<div class="round-dots" title="讨论轮数" aria-label="已完成 ${s.rounds_used} / ${s.max_rounds} 轮">${dots}</div>` : ""}
        </div>
        <div class="card">
          <div class="chat" id="chat">${chat}</div>
          <div id="notes"></div>
          <div id="controls">${controls}</div>
        </div>
      </div>`;

    bindSessionControls(s, t);
  }

  function rejudgmentHtml(s, topic) {
    const same = s.final_stance ? s.final_stance === s.initial_stance : false;
    return `
      <div class="notice">初始立场：${stanceChip(topic, s.initial_stance)}。请重新选择立场；若明确立场与初始相同，需选择支持程度的变化。</div>
      <div class="stance-stage" id="re-stage">${stanceStageHtml(topic, "", true)}</div>
      <div id="certainty-box" style="display:none">
        <p class="muted" style="margin:0 0 6px">请选择本次讨论对你支持程度的影响：</p>
        <div class="certainty-row" id="certainty-row">
          ${Object.entries(CERTAINTY_NAMES).map(([k, v]) => `
            <button class="certainty-chip" data-v="${k}">${v}</button>`).join("")}
        </div>
      </div>
      <label class="field" style="margin-top:16px"><span>理由（可留空）</span>
        <textarea id="re-reason" placeholder="听完两侧声音之后……"></textarea>
      </label>
      <button class="btn btn-primary btn-lg" id="btn-rejudge-final" disabled>提交重新判断</button>`;
  }

  function bindSessionControls(s, t) {
    const refresh = () => pageSession(s.id).catch(handleErr);

    const sendBtn = document.getElementById("btn-send");
    if (sendBtn) {
      const input = document.getElementById("chat-input");
      const turn = currentReplyTurn(s);
      const options = turn?.options || [];
      const branches = turn?.reply_branches || [];
      const branchButtons = [...document.querySelectorAll("#controls [data-reply-branch]")];
      const replyButtons = [...document.querySelectorAll("#controls [data-reply-index]")];
      const other = document.getElementById("btn-other-reply");
      const buttons = [sendBtn, ...replyButtons, ...branchButtons];
      const reasons = document.getElementById("reply-reasons");
      const reasonList = document.getElementById("reply-reason-list");
      let activeBranch;
      let generated = "";

      function updateDraft() {
        const selected = [...reasonList.querySelectorAll("input:checked")];
        const next = [activeBranch.claim, ...selected.map((box) => activeBranch.reasons[Number(box.value)])].join("\n");
        const manual = generated && (input.value === generated || input.value.startsWith(`${generated}\n`))
          ? input.value.slice(generated.length).trim() : input.value.trim();
        generated = next;
        input.value = [generated, manual].filter(Boolean).join("\n\n");
      }

      branchButtons.forEach((button) => {
        button.onclick = () => {
          const branch = branches[Number(button.dataset.replyBranch)];
          if (activeBranch === branch) return;
          activeBranch = branch;
          branchButtons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
          reasonList.innerHTML = branch.reasons.map((reason, index) =>
            `<label><input type="checkbox" value="${index}"> ${esc(reason)}</label>`).join("");
          reasons.hidden = false;
          document.getElementById("chat-compose").hidden = false;
          other.setAttribute("aria-expanded", "true");
          updateDraft();
        };
      });
      if (reasonList) reasonList.onchange = updateDraft;
      if (other) {
        buttons.push(other);
        other.onclick = () => {
          document.getElementById("chat-compose").hidden = false;
          other.setAttribute("aria-expanded", "true");
          input.focus();
        };
      }
      async function submitReply(text) {
        if (sendBtn.disabled) return;
        if (!text) { toast("先写下你的回应", "err"); return; }
        buttons.forEach((button) => { button.disabled = true; });
        if (reasons) reasons.disabled = true;
        input.readOnly = true;
        try {
          const d = await API.sessionMessage(s.id, text);
          await pageSession(s.id, d);
          const notes = document.getElementById("notes");
          if (notes) notes.innerHTML = (d.notes || []).map((n) => `<div class="notice blue">※ ${esc(n)}</div>`).join("");
        } catch (e) {
          buttons.forEach((button) => { button.disabled = false; });
          if (reasons) reasons.disabled = false;
          input.readOnly = false;
          handleErr(e);
        }
      }
      sendBtn.onclick = () => submitReply(input.value.trim());
      replyButtons.forEach((button) => {
        button.onclick = () => submitReply(options[Number(button.dataset.replyIndex)]);
      });
    }
    const endBtn = document.getElementById("btn-end");
    if (endBtn) {
      endBtn.onclick = () => confirmModal("结束讨论？", "跳过剩余的挑战，直接进入重新判断。", "结束讨论", async () => {
        await API.sessionSkip(s.id, "end_discussion");
        refresh();
      });
    }
    const nojudgeBtn = document.getElementById("btn-nojudge");
    if (nojudgeBtn) {
      nojudgeBtn.onclick = () => confirmModal("暂不判断？", "将记录为「暂不判断」，不计入立场分布统计。", "暂不判断", async () => {
        await API.sessionSkip(s.id, "no_judgment");
        refresh();
      });
    }
    const seg = document.getElementById("intensity-seg");
    if (seg) {
      seg.querySelectorAll("button").forEach((b) => {
        b.onclick = async () => {
          try {
            await API.patchSession(s.id, { intensity: b.dataset.v });
            toast("挑战强度已调整", "ok");
            refresh();
          } catch (e) { handleErr(e); }
        };
      });
    }
    const finishBtn = document.getElementById("btn-finish");
    if (finishBtn) {
      finishBtn.onclick = async () => {
        try {
          const f = await API.finishSession(s.id);
          renderFeedback(f, t);
        } catch (e) { handleErr(e); }
      };
    }

    // 重新判断面板（两种状态复用）
    bindStancePick(s, t, refresh);
  }

  function bindStancePick(s, topic, refresh) {
    const stage = document.getElementById("re-stage");
    if (!stage) return;
    let picked = "";
    let certainty = "";
    const finalBtn = document.getElementById("btn-rejudge-final");
    const updateBtn = () => {
      if (!finalBtn) return;
      const same = picked && picked !== "undecided" && picked === s.initial_stance;
      finalBtn.disabled = !picked || (same && !certainty);
    };
    stage.querySelectorAll(".stance-card").forEach((card) => {
      card.onclick = () => {
        picked = card.dataset.key;
        selectStanceCard(stage, card);
        const box = document.getElementById("certainty-box");
        if (box) box.style.display = picked !== "undecided" && picked === s.initial_stance ? "block" : "none";
        if (box && (picked === "undecided" || picked !== s.initial_stance)) { certainty = ""; stage.dataset.certainty = ""; }
        updateBtn();
      };
    });
    const crow = document.getElementById("certainty-row");
    if (crow) {
      crow.querySelectorAll(".certainty-chip").forEach((chip) => {
        chip.onclick = () => {
          crow.querySelectorAll(".certainty-chip").forEach((c) => c.classList.remove("on"));
          chip.classList.add("on");
          certainty = chip.dataset.v;
          updateBtn();
        };
      });
    }
    if (finalBtn) {
      finalBtn.onclick = async () => {
        const reason = (document.getElementById("re-reason") || {}).value || "";
        try {
          await API.rejudgment(s.id, picked, reason.trim(), picked !== "undecided" && picked === s.initial_stance ? certainty : "");
          const f = await API.finishSession(s.id);
          renderFeedback(f, topic);
        } catch (e) { handleErr(e); }
      };
    }
    const rejudgeBtn = document.getElementById("btn-rejudge");
    if (rejudgeBtn) {
      // initial_judgment 状态补交
      rejudgeBtn.onclick = async () => {
        const stanceCard = stage.querySelector('[aria-pressed="true"]');
        if (!stanceCard) { toast("请先选择立场", "err"); return; }
        const reason = document.getElementById("reason-input").value.trim();
        try {
          await API.judgment(s.id, stanceCard.dataset.key, reason);
          refresh();
        } catch (e) { handleErr(e); }
      };
    }
  }

  /* ================= 群体反馈 ================= */
  function distributionSuppressed(distribution) {
    return distribution.suppressed === true || distribution.n == null ||
      distribution.n_bucket === '<10' || distribution.groups == null;
  }

  function distributionPercent(group, cell) {
    if (!group || group.suppressed || !cell || cell.suppressed) return null;
    const percent = cell.percent;
    // Render only server-provided percentages; hidden/missing is never zero.
    return Number.isFinite(percent) && percent >= 0 && percent <= 100 ? percent : null;
  }

  function distributionHtml(distribution) {
    if (distributionSuppressed(distribution)) {
      return '<p class="notice" role="status">样本不足 10 暂不展示统计</p>';
    }
    const groups = distribution.groups;
    const titles = { initial: '初始立场分布', final: '重新判断后分布', changed: '立场变化' };
    const changed = groups.changed?.cells?.find((cell) => cell.id === 'changed');
    const undecided = groups.final?.cells?.find((cell) => cell.id === 'undecided');
    const summary = [
      distributionPercent(groups.changed, changed) != null && Number.isFinite(distribution.switched)
        ? `改变立场 ${distribution.switched} 人` : '',
      distributionPercent(groups.final, undecided) != null && Number.isFinite(distribution.no_judgment)
        ? `暂不判断 ${distribution.no_judgment} 人` : '',
    ].filter(Boolean).join(' · ');
    return `<p class="muted">共 ${esc(distribution.n)} 人完成判断。</p>
      <div class="dist-grid">${Object.entries(titles).map(([phase, title]) => {
        const group = groups[phase];
        if (!group) return '';
        return `<div><p class="faint">${title}</p>
          ${(group.cells || []).map((cell) => {
            const percent = distributionPercent(group, cell);
            return `<div class="bar-row">
              <div class="bar-meta"><b>${esc(cell.label || cell.id)}</b><span class="muted">${percent == null ? '比例隐藏' : `${percent}%`}</span></div>
              ${percent == null ? '' : `<div class="bar" aria-hidden="true"><i class="${cell.id === 'support' ? 'teal' : 'rose'}" style="width:${percent}%"></i></div>`}
            </div>`;
          }).join('') || '<p class="muted">比例隐藏</p>'}
        </div>`;
      }).join('')}</div>${summary ? `<p class="muted">${esc(summary)}</p>` : ''}`;
  }

  function renderFeedback(f, topic) {
    const d = f.feedback.distribution;
    const ov = d.overall;
    const retention = f.retention || {};
    const retentionNote = retention.history_saved
      ? "你的对话文本与判断已按当前数据权限保存，可在「数据统计」回看。"
      : "已按数据权限设置清除对话文本；是否计入匿名统计取决于你的独立授权，可在「我的-设置」调整。";

    $app().innerHTML = `
      <div class="read-wrap">
        <div class="page-head">
          <h2 class="page-title">${esc(topic.title)}</h2>
        </div>
        <div class="card">
          <h3 class="card-title">立场分布</h3>
          ${distributionHtml(ov)}
        </div>

        <div class="notice blue">※ ${esc(retentionNote)}</div>

        ${(f.feedback.related_topics || []).length ? `
        <div class="card">
          <h3 class="card-title">相关议题</h3>
          <div class="topic-grid" style="grid-template-columns:1fr 1fr">
            ${f.feedback.related_topics.map((r) => `
              <div class="topic-card compact" data-goto="#/topic/${esc(r.id)}">
                <div class="domain">${esc(DOMAIN_NAMES[r.domain] || r.domain)}</div>
                <h3>${esc(r.title)}</h3>
                <div class="summary">${esc(r.summary)}</div>
              </div>`).join("")}
          </div>
        </div>` : ""}

        <div class="card">
          <h3 class="card-title">分享观点</h3>
          ${S.user ? `
          <div style="display:flex;gap:10px">
            <input type="text" id="fb-wall-input" maxlength="200" placeholder="输入观点（200 字内）" />
            <button class="btn btn-primary" id="fb-wall-share">分享</button>
          </div>` : `<p class="faint">登录后可以分享观点。</p>`}
          <div id="fb-wall-list" style="margin-top:14px">
            ${(f.feedback.opinions || []).map((o) => wallItemHtml(o)).join("") || '<p class="faint">暂无观点。</p>'}
          </div>
        </div>

        <div style="display:flex;gap:12px;margin-top:22px">
          <a class="btn btn-primary" href="#/stats">查看数据统计</a>
          <a class="btn" href="#/debates">就此议题发起辩论</a>
          <a class="btn btn-ghost" href="#/">返回议题列表</a>
        </div>
      </div>`;

    document.querySelectorAll("[data-goto]").forEach((el) => { el.onclick = () => { location.hash = el.dataset.goto; }; });
    const shareBtn = document.getElementById("fb-wall-share");
    if (shareBtn) {
      shareBtn.onclick = async () => {
        const input = document.getElementById("fb-wall-input");
        const content = input.value.trim();
        if (!content) { toast("先写点什么吧", "err"); return; }
        try {
          const o = await API.shareOpinion(topic.id, content);
          document.getElementById("fb-wall-list").insertAdjacentHTML("afterbegin", wallItemHtml(o));
          input.value = "";
          toast("已分享", "ok");
        } catch (e) { handleErr(e); }
      };
    }
    document.querySelectorAll("[data-like]").forEach((btn) => {
      btn.onclick = async () => {
        try { const r = await API.likeOpinion(Number(btn.dataset.like)); btn.textContent = `♡ ${r.likes}`; }
        catch (e) { toast(e.message, "err"); }
      };
    });
  }

  /* ================= 辩论场 ================= */
  async function pageDebates() {
    const topics = await API.topics();
    if (!S.debatesTopic && topics.length) S.debatesTopic = topics[0].id;
    const cur = topics.find((t) => t.id === S.debatesTopic) || topics[0];

    $app().innerHTML = `
      <div class="page-head display">
        <h2 class="page-title display">空谷传响</h2>
      </div>
      <div class="card">
        <h3 class="card-title">选择议题与你的立场</h3>
        <label class="field"><span>议题</span>
          <select id="deb-topic">
            ${topics.map((t) => `<option value="${esc(t.id)}" ${cur && t.id === cur.id ? "selected" : ""}>${esc(t.title)}</option>`).join("")}
          </select>
        </label>
        <div class="stance-stage compact" id="deb-stance">${cur ? stanceStageHtml(cur, S.debatesStance) : ""}</div>
      </div>
      <div class="grid grid-2" style="margin-top:18px">
        <div class="card mode-card">
          <div class="card-title-row">
            <h3 class="card-title">人机辩论</h3>
            <button class="btn btn-sm" id="agent-settings-toggle" type="button">⚙ 设置</button>
            <div class="session-controls" id="agent-controls" style="display:none">
            <span class="intensity-pick">强度：
              <span class="seg" id="agent-intensity">
                ${["gentle", "balanced", "sharp"].map((k) => `
                  <button data-v="${k}" class="${k === "balanced" ? "on" : ""}">${INTENSITY_NAMES[k]}</button>`).join("")}
              </span>
            </span>
            <span class="intensity-pick">每人轮数：
              <select id="agent-rounds" style="width:80px">
                ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${n === 3 ? "selected" : ""}>${n}</option>`).join("")}
              </select>
            </span>
            </div>
          </div>
          <button class="btn btn-primary btn-lg" id="btn-agent">开始人机辩论</button>
        </div>
        <div class="card mode-card">
          <h3 class="card-title">人人辩论</h3>
          <button class="btn btn-primary btn-lg" id="btn-human">进入匹配队列</button>
          <div id="queue-area"></div>
        </div>
      </div>`;

    let stance = S.debatesStance;
    let agentIntensity = "balanced";
    const topicSel = document.getElementById("deb-topic");
    topicSel.onchange = () => { S.debatesTopic = topicSel.value; S.debatesStance = ""; pageDebates().catch(handleErr); };
    const agentCtl = document.getElementById("agent-controls");
    document.getElementById("agent-settings-toggle").onclick = () => {
      const open = agentCtl.style.display === "none";
      agentCtl.style.display = open ? "flex" : "none";
    };
    const stageEl = document.getElementById("deb-stance");
    stageEl.querySelectorAll(".stance-card").forEach((card) => {
      card.onclick = () => {
        selectStanceCard(stageEl, card);
        stance = card.dataset.key;
        S.debatesStance = stance;
      };
    });
    document.querySelectorAll("#agent-intensity button").forEach((b) => {
      b.onclick = () => {
        document.querySelectorAll("#agent-intensity button").forEach((x) => x.classList.remove("on"));
        b.classList.add("on");
        agentIntensity = b.dataset.v;
      };
    });

    const needStance = () => {
      if (!requireAuth()) return false;
      if (!stance) { toast("请先选择你的立场", "err"); return false; }
      return true;
    };

    document.getElementById("btn-agent").onclick = async () => {
      if (!needStance()) return;
      try {
        const rounds = Number(document.getElementById("agent-rounds").value);
        const d = await API.createDebate({
          topic_id: S.debatesTopic, mode: "agent", stance,
          intensity: agentIntensity, max_rounds: rounds,
        });
        location.hash = `#/debate/${d.debate.id}`;
      } catch (e) { handleErr(e); }
    };

    document.getElementById("btn-human").onclick = async () => {
      if (!needStance()) return;
      try {
        const r = await API.createDebate({ topic_id: S.debatesTopic, mode: "human", stance });
        if (r.status === "matched") {
          toast("匹配成功！", "ok");
          location.hash = `#/debate/${r.debate.id}`;
        } else {
          showQueue(r.lobby);
        }
      } catch (e) { handleErr(e); }
    };

    function showQueue(lobby) {
      const area = document.getElementById("queue-area");
      const started = Date.now();
      const render = (lb) => {
        const waited = Math.floor((Date.now() - started) / 1000);
        area.innerHTML = `
          <div class="queue-panel">
            <div class="queue-orb">⏳</div>
            <p class="serif" style="color:var(--paper);font-size:17px;margin:0 0 6px">正在等待匹配…</p>
            <p class="muted">队列第 ${lb.position} 位 · 已等待 ${waited} 秒</p>
            <div style="display:flex;gap:10px;justify-content:center;margin-top:16px">
              <button class="btn btn-ghost" id="q-cancel">取消排队</button>
              ${waited >= lb.suggest_agent_after ? '<button class="btn btn-primary" id="q-toagent">不想等了，转人机辩论</button>' : ""}
            </div>
          </div>`;
        document.getElementById("q-cancel").onclick = async () => {
          stopTimers();
          try { await API.cancelLobby(lb.id); } catch { /* 忽略 */ }
          toast("已退出队列");
          area.innerHTML = "";
        };
        const toAgent = document.getElementById("q-toagent");
        if (toAgent) {
          toAgent.onclick = async () => {
            stopTimers();
            try {
              const d = await API.lobbyToAgent(lb.id, { intensity: agentIntensity, max_rounds: 3 });
              location.hash = `#/debate/${d.debate.id}`;
            } catch (e) { handleErr(e); }
          };
        }
      };
      render(lobby);
      stopTimers();
      S.lobbyTimer = setInterval(async () => {
        try {
          const r = await API.pollLobby(lobby.id);
          if (r.status === "matched") {
            stopTimers();
            toast("匹配成功", "ok");
            location.hash = `#/debate/${r.debate.id}`;
          } else if (r.status === "waiting") {
            render(r.lobby);
          } else {
            stopTimers();
            area.innerHTML = '<div class="empty">排队已取消。</div>';
          }
        } catch (e) { stopTimers(); }
      }, 3000);
    }
  }

  /* ================= 辩论房间 ================= */
  async function pageDebate(id) {
    if (!S.user) { location.hash = "#/auth"; return; }
    const d = await API.debate(id);
    const t = d.topic;
    const me = (d.participants || []).find((p) => p.side === d.viewer_side) || {};
    const opp = (d.participants || []).find((p) => p.side !== d.viewer_side) || {};
    const myMsgs = (d.messages || []).filter((m) => m.kind === "user" && m.side === d.viewer_side).length;
    const myTurn = d.status === "active" && (d.mode === "agent" || d.turn_side === d.viewer_side);

    const msgs = (d.messages || []).map((m) => {
      const mine = m.side === d.viewer_side;
      const who = m.kind === "agent" ? "反方 Agent" : mine ? "我" : esc(opp.nickname || "对方");
      return `
        <div class="msg ${mine ? "user" : "agent"}">
          <div class="who">${mine ? "我" : "反"}</div>
          <div>
            <div class="bubble">${esc(m.content)}</div>
            <div class="stamp">${who} · 第 ${m.round_no} 回合 · ${fmtTime(m.created_at)}</div>
          </div>
        </div>`;
    }).join("");

    const endReasonText = { agreed: "一方认同对方", withdraw: "一方收回观点", rounds: "轮次用尽" }[d.end_reason] || d.end_reason;

    let actionArea = "";
    if (d.status === "active") {
      actionArea = myTurn
        ? `
        <label class="field"><span>你的回合（第 ${myMsgs + 1} / ${d.max_rounds} 轮）</span>
          <textarea id="deb-input" placeholder="输入你的发言"></textarea></label>
        <div class="session-controls">
          <button class="btn btn-primary" id="deb-send">发言</button>
          <span class="faint">可随时结束辩论</span>
        </div>`
        : `<div class="empty"><div class="glyph">⏳</div>等待对方发言……</div>`;
      actionArea += `
        <div class="session-controls" style="margin-top:18px;border-top:1px dashed var(--line);padding-top:14px">
          <span class="faint">结束辩论：</span>
          <button class="btn btn-sm" data-fin="agreed">以「认同对方」结束</button>
          <button class="btn btn-sm" data-fin="withdraw">以「收回观点」结束</button>
          <button class="btn btn-sm" data-fin="rounds">以「轮次用尽」结束</button>
        </div>`;
    } else {
      const needStanceAfter = !me.stance_after;
      actionArea = `
        <div class="notice blue">辩论结束：${esc(endReasonText)}${d.retention_note ? `。${esc(d.retention_note)}` : ""}</div>
        ${needStanceAfter ? `
        <h3 class="card-title" style="margin-top:18px">记录辩论后立场</h3>
        <div class="stance-stage" id="after-stage">${stanceStageHtml(t, me.stance)}</div>
        <div id="after-certainty" style="display:none">
          <p class="muted" style="margin:0 0 6px">请选择本场辩论对你支持程度的影响：</p>
          <div class="certainty-row" id="after-certainty-row">
            ${Object.entries(CERTAINTY_NAMES).map(([k, v]) => `<button class="certainty-chip" data-v="${k}">${v}</button>`).join("")}
          </div>
        </div>
        <button class="btn btn-primary" id="after-submit" disabled style="margin-top:14px">提交辩论后立场</button>` : `
        <div class="notice">你辩论后的立场：${stanceChip(t, me.stance_after)}${me.certainty_after ? ` · ${esc(CERTAINTY_NAMES[me.certainty_after] || "")}` : ""}</div>`}
        <label class="field" style="margin-top:16px"><span>分享一条观点到观点墙（可选）</span>
          <input type="text" id="share-input" maxlength="200" placeholder="输入要分享的观点（200 字内）" />
        </label>
        <div style="display:flex;gap:10px">
          <button class="btn" id="share-btn">分享到观点墙</button>
          <a class="btn btn-primary" href="#/stats">查看数据统计</a>
          <a class="btn btn-ghost" href="#/debates">返回辩论擂台</a>
        </div>`;
    }

    $app().innerHTML = `
      <div class="session-shell">
        <div class="page-head">
          <h2 class="page-title">${esc(t.title)}</h2>
        </div>
        <div class="debate-duel">
          <div class="duel-side">
            <div class="s-name">${esc(me.nickname || "我")}</div>
            <div class="s-stance">${stanceChip(t, me.stance)}</div>
            ${d.status === "active" && myTurn ? '<div class="turn-flag">▸ 轮到你发言</div>' : ""}
          </div>
          <div class="duel-vs">对</div>
          <div class="duel-side">
            <div class="s-name">${esc(opp.nickname || "对方")}</div>
            <div class="s-stance">${stanceChip(t, opp.stance)}</div>
            ${d.status === "active" && !myTurn ? '<div class="turn-flag">▸ 对方思考中</div>' : ""}
          </div>
        </div>
        <div class="card">
          <div class="chat">${msgs || '<div class="empty"><div class="glyph">🕊</div>暂无发言，请输入第一条发言。</div>'}</div>
          <div id="deb-notes"></div>
          ${actionArea}
        </div>
      </div>`;

    // 发言
    const sendBtn = document.getElementById("deb-send");
    if (sendBtn) {
      sendBtn.onclick = async () => {
        const input = document.getElementById("deb-input");
        const content = input.value.trim();
        if (!content) { toast("先写下你的论证", "err"); return; }
        sendBtn.disabled = true;
        try {
          const r = await API.debateMessage(id, content);
          document.getElementById("deb-notes").innerHTML =
            (r.notes || []).map((n) => `<div class="notice blue">※ ${esc(n)}</div>`).join("");
          if (d.mode === "human") { pageDebate(id).catch(handleErr); }
          else { pageDebate(id).catch(handleErr); }
        } catch (e) { sendBtn.disabled = false; handleErr(e); }
      };
    }

    // 人人辩论：等对方时轮询
    if (d.status === "active" && d.mode === "human" && !myTurn) {
      stopTimers();
      S.debateTimer = setInterval(async () => {
        try {
          const r = await API.debate(id);
          if (r.turn_side === r.viewer_side) { stopTimers(); pageDebate(id).catch(handleErr); }
        } catch { stopTimers(); }
      }, 4000);
    }

    // 结束按钮
    document.querySelectorAll("[data-fin]").forEach((btn) => {
      btn.onclick = () => {
        const labels = {
          agreed: ["确认结束？", "将以「认同对方」结束这场辩论。"],
          withdraw: ["确认结束？", "将以「收回观点」结束这场辩论。"],
          rounds: ["确认结束？", "将以「轮次用尽」结束这场辩论。"],
        };
        const reason = btn.dataset.fin;
        confirmModal(labels[reason][0], labels[reason][1], "结束", async () => {
          await API.finishDebate(id, reason);
          pageDebate(id).catch(handleErr);
        });
      };
    });

    // 辩论后立场
    const afterStage = document.getElementById("after-stage");
    if (afterStage) {
      let picked = "";
      let certainty = "";
      const submitBtn = document.getElementById("after-submit");
      const update = () => { submitBtn.disabled = !picked || (picked === me.stance && !certainty); };
      afterStage.querySelectorAll(".stance-card").forEach((card) => {
        card.onclick = () => {
          selectStanceCard(afterStage, card);
          picked = card.dataset.key;
          document.getElementById("after-certainty").style.display = picked === me.stance ? "block" : "none";
          update();
        };
      });
      document.querySelectorAll("#after-certainty-row .certainty-chip").forEach((chip) => {
        chip.onclick = () => {
          document.querySelectorAll("#after-certainty-row .certainty-chip").forEach((c) => c.classList.remove("on"));
          chip.classList.add("on");
          certainty = chip.dataset.v;
          update();
        };
      });
      submitBtn.onclick = async () => {
        try {
          await API.stanceAfter(id, picked, picked === me.stance ? certainty : "");
          toast("已记录你辩论后的立场", "ok");
          pageDebate(id).catch(handleErr);
        } catch (e) { handleErr(e); }
      };
    }

    // 分享
    const shareBtn = document.getElementById("share-btn");
    if (shareBtn) {
      shareBtn.onclick = async () => {
        const content = document.getElementById("share-input").value.trim();
        if (!content) { toast("先写下那句话", "err"); return; }
        try {
          await API.shareDebateArgument(id, content);
          toast("已分享到观点墙", "ok");
          document.getElementById("share-input").value = "";
        } catch (e) { handleErr(e); }
      };
    }
  }

  /* ================= 数据统计 ================= */
  function downloadSessionReview(session) {
    const data = {
      id: session.id,
      topic: { id: session.topic_id, title: session.topic.title },
      initial_judgment: {
        stance: session.initial_stance,
        stance_label: session.initial_stance_label,
        reason: session.initial_reason,
      },
      final_judgment: {
        stance: session.final_stance,
        stance_label: session.final_stance_label,
        reason: session.final_reason,
        certainty_shift: session.certainty_shift,
      },
      messages: session.messages,
    };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `session-${session.id}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function pageStats() { return renderStats(""); }
  async function pageStatsSub(sub) { return renderStats(sub); }
  async function renderStats(sub) {
    const routeHash = location.hash;
    if (!S.user) {
      $app().innerHTML = `
        <div class="empty" style="padding:90px 20px">
          <div class="glyph">🌀</div>
          <p class="serif-title">请先登录后查看数据统计</p>
          <p class="muted">登录后可查看判断历史、辩论记录、个人画像与周报。</p>
          <a class="btn btn-primary" href="#/auth" style="margin-top:16px">去登录</a>
        </div>`;
      return;
    }

    // 点进对应板块时，分别询问开启该数据权限（默认关闭）
    const CONSENT_BY_SUB = {
      weekly: { item: "allow_weekly", title: "开启周报统计？", text: "开启后，系统会为你汇总本周完成的判断与辩论，生成个人周报。可随时在「我的-设置」关闭。" },
      groups: { item: "allow_stats", title: "开启匿名统计？", text: "开启后，你的判断会以匿名方式计入群体分布统计。样本不足 10 时不展示百分比，避免反推个体。" },
      sessions: { item: "allow_history", title: "保存判断历史？", text: "开启后，会保存你的判断会话与对话文本，供你回看。可随时在「我的-设置」关闭并清除。" },
      debates: { item: "allow_history", title: "保存辩论历史？", text: "开启后，会保存你的辩论记录与发言，供你回看。可随时在「我的-设置」关闭并清除。" },
    };
    if (CONSENT_BY_SUB[sub]) {
      await ensureConsent(CONSENT_BY_SUB[sub].item, CONSENT_BY_SUB[sub].title, CONSENT_BY_SUB[sub].text);
    }

    if (location.hash !== routeHash) return;
    const [mine, topics] = await Promise.all([API.myStats(), API.topics()]);
    const p = mine.profile;
    const pctText = (v) => v == null ? "—" : `${Math.round(v * 100)}%`;

    const distCards = await Promise.all(
      topics.map(async (t) => {
        try { return { t, d: await API.topicStats(t.id) }; }
        catch { return null; }
      })
    );

    if (location.hash !== routeHash) return;
    const distCardHtml = ({ t, d }) => {
      const ov = d.overall;
      return `
        <div class="card">
          <h3 class="card-title">${esc(t.title)}</h3>
          ${distributionHtml(ov)}
          <button class="btn btn-sm btn-ghost" data-group="${esc(t.id)}" style="margin-top:12px">按年龄段分组</button>
          <div id="group-area-${esc(t.id)}"></div>
        </div>`;
    };

    const sessionItem = (s) => {
      const topic = topics.find((t) => t.id === s.topic_id);
      return `
      <div class="history-item">
        <div class="h-row">
          <span class="h-title">${esc(s.topic_title)}</span>
          ${stanceChip(topic, s.initial_stance, s.initial_stance_label)}
          <span class="faint">→</span>
          ${s.finished ? stanceChip(topic, s.final_stance, s.final_stance_label) : '<span class="chip">进行中</span>'}
          ${s.changed ? '<span class="chip chip-gold">改变了立场</span>' : ""}
          ${s.certainty_label ? `<span class="chip chip-violet">${esc(s.certainty_label)}</span>` : ""}
          <span class="faint">${fmtTime(s.created_at)}</span>
          ${!s.finished ? `<button class="btn btn-sm btn-danger" data-del-session="${esc(s.id)}">删除</button>` : ""}
        </div>
        <div class="h-detail">讨论 ${s.rounds_used}/${s.max_rounds} 轮${s.state_label ? ` · ${esc(s.state_label)}` : ""}</div>
        ${s.finished ? `
          <details class="session-review" data-session-review="${esc(s.id)}">
            <summary><span class="review-open">展开回顾</span><span class="review-close">收起回顾</span></summary>
            <div class="session-review-body"></div>
          </details>` : ""}
      </div>`;
    };

    const debateItem = (dv) => `
      <div class="history-item">
        <div class="h-row">
          <span class="h-title">${esc(dv.topic_title)}</span>
          <span class="chip chip-violet">${dv.mode === "agent" ? "人机" : "人人"}</span>
          ${dv.status === "finished" ? '<span class="chip">已结束</span>' : '<span class="chip chip-gold">进行中</span>'}
          ${stanceChip(null, dv.stance)}
          ${dv.stance_after ? `<span class="faint">→</span>${stanceChip(null, dv.stance_after)}` : ""}
          ${dv.certainty_label ? `<span class="chip chip-gold">${esc(dv.certainty_label)}</span>` : ""}
          <span class="faint">${fmtTime(dv.created_at)}</span>
          ${dv.status === "active" ? `<a class="btn btn-sm" href="#/debate/${esc(dv.id)}">回到房间</a>` : ""}
        </div>
        <div class="h-detail">对手：${esc(dv.opponent_nickname || "—")}（${dv.opponent_kind === "agent" ? "Agent" : "真人"}，${dv.opponent_stance ? { support: "支持", oppose: "反对" }[dv.opponent_stance] || esc(dv.opponent_stance) : "—"}）
          ${dv.end_reason ? ` · 结束方式：${{ agreed: "认同对方", withdraw: "收回观点", rounds: "轮次已尽" }[dv.end_reason] || esc(dv.end_reason)}` : ""}
        </div>
        ${(dv.messages || []).length ? `
        <details class="debate-msgs" style="margin-top:10px">
          <summary class="faint" style="cursor:pointer">回看全部 ${dv.messages.length} 条发言</summary>
          <div style="margin-top:8px">
            ${dv.messages.map((m) => `
              <div class="dm ${m.side === dv.my_side ? "user-side" : "agent-side"}">
                <div class="who">${m.kind === "agent" ? "反方 Agent" : m.side === dv.my_side ? "我" : esc(dv.opponent_nickname || "对方")} · 第 ${m.round_no} 回合</div>
                ${esc(m.content)}
              </div>`).join("")}
          </div>
        </details>` : dv.status === "finished" ? '<div class="faint" style="margin-top:8px">（因双方数据权限设置，发言未保留）</div>' : ""}
      </div>`;

    const profileCard = `
      <div class="tiles profile-tiles">
        <div class="tile"><div class="num">${p.participated}</div><div class="lbl">完成的判断</div></div>
        <div class="tile"><div class="num">${p.switched}${p.switch_rate != null ? `<span style="font-size:13px;color:var(--text-faint)"> · ${pctText(p.switch_rate)}</span>` : ""}</div><div class="lbl">改变立场的比例</div></div>
        <div class="tile"><div class="num">${p.minority_times}</div><div class="lbl">身处少数派的次数</div></div>
        <div class="tile"><div class="num">${p.certainty_rate != null ? pctText(p.certainty_rate) : "—"}</div><div class="lbl">立场未变时更笃定的比例</div></div>
        <div class="tile"><div class="num">${p.debates_finished}</div><div class="lbl">完成的辩论</div></div>
        <div class="tile"><div class="num">${p.days_active}</div><div class="lbl">活跃天数</div></div>
      </div>`;

    const weeklyBody = mine.weekly ? `
      <div class="tiles">
        <div class="tile"><div class="num">${mine.weekly.participated}</div><div class="lbl">本周完成的判断</div></div>
        <div class="tile"><div class="num">${mine.weekly.switched}</div><div class="lbl">本周改变立场</div></div>
        <div class="tile"><div class="num">${mine.weekly.debates_finished}</div><div class="lbl">本周完成的辩论</div></div>
        <div class="tile"><div class="num">${mine.weekly.minority_times}</div><div class="lbl">本周身处少数派</div></div>
        <div class="tile"><div class="num">${mine.weekly.certainty_more}</div><div class="lbl">更笃定了</div></div>
        <div class="tile"><div class="num">${mine.weekly.certainty_understand}</div><div class="lbl">更能理解对方</div></div>
      </div>
      ${mine.weekly.topics_seen.length ? `<p class="muted" style="margin:14px 0 0">本周参与的议题：${mine.weekly.topics_seen.map((id) => esc((topics.find((t) => t.id === id) || {}).title || id)).join("、")}</p>` : ""}`
    : `<p class="muted">${esc(mine.weekly_note || "")}</p>`;

    const groupsBody = distCards.filter(Boolean).map(distCardHtml).join("") || '<p class="faint">还没有可展示的群体数据。</p>';
    const sessionsBody = mine.sessions.length ? mine.sessions.map(sessionItem).join("") : '<div class="empty"><div class="glyph">🖋</div>暂无判断记录。</div>';
    const debatesBody = mine.debates.length ? mine.debates.map(debateItem).join("") : '<div class="empty"><div class="glyph">⚔️</div>暂无辩论记录。</div>';

    const SUBS = {
      weekly: { title: "本周统计", body: `<div class="card">${weeklyBody}</div>` },
      groups: { title: "群体分布", body: groupsBody },
      sessions: { title: "我的判断历史", body: `<div class="card">${sessionsBody}</div>` },
      debates: { title: "我的辩论历史", body: `<div class="card">${debatesBody}</div>` },
    };

    if (sub && SUBS[sub]) {
      const s = SUBS[sub];
      $app().innerHTML = `
        <div class="subbar"><a class="back" href="#/stats">返回</a></div>
        <div class="page-head"><h2 class="page-title">${s.title}</h2></div>
        ${s.body}`;
    } else {
      $app().innerHTML = `
        <div class="page-head display">
          <h2 class="page-title display">坐观回澜</h2>
          ${mine.note ? `<div class="notice">※ ${esc(mine.note)}</div>` : ""}
        </div>
        ${profileCard}
        <div class="jump-list" style="margin-top:18px">
          <a class="jump-item" href="#/stats/weekly"><span class="ji-main"><span class="ji-title">本周统计</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/stats/groups"><span class="ji-main"><span class="ji-title">群体分布</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/stats/sessions"><span class="ji-main"><span class="ji-title">我的判断历史</span><span class="ji-sub">${mine.sessions.length} 条</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/stats/debates"><span class="ji-main"><span class="ji-title">我的辩论历史</span><span class="ji-sub">${mine.debates.length} 条</span></span><span class="ji-go">›</span></a>
        </div>`;
    }

    // 分组统计
    document.querySelectorAll("[data-group]").forEach((btn) => {
      btn.onclick = async () => {
        const tid = btn.dataset.group;
        const area = document.getElementById(`group-area-${tid}`);
        if (area.childElementCount) { area.innerHTML = ""; btn.textContent = "按年龄段分组"; return; }
        btn.disabled = true;
        try {
          const g = await API.topicStats(tid, "age_group");
          const columns = new Map();
          (g.groups || []).forEach((grp) => (grp.groups?.final?.cells || []).forEach((cell) => columns.set(cell.id, cell.label || cell.id)));
          if (!columns.size) (g.options || []).forEach((option) => columns.set(option.key, option.label));
          const rows = (g.groups || []).map((grp) => {
            if (distributionSuppressed(grp)) return `<tr>
              <td>${esc(grp.group)} 岁</td><td colspan="${1 + columns.size}">样本不足 10 暂不展示统计</td></tr>`;
            return `<tr>
              <td>${esc(grp.group)} 岁</td><td>${esc(grp.n)} 人</td>
              ${[...columns.keys()].map((id) => {
                const group = grp.groups?.final;
                const percent = distributionPercent(group, group?.cells?.find((cell) => cell.id === id));
                return `<td>${percent == null ? '比例隐藏' : `${percent}%`}</td>`;
              }).join('')}
            </tr>`;
          }).join("");
          area.innerHTML = `
            <table class="list" style="margin-top:12px">
              <thead><tr><th>年龄段</th><th>样本</th>${[...columns.values()].map((label) => `<th>${esc(label)}</th>`).join("")}</tr></thead>
              <tbody>${rows || `<tr><td colspan="${2 + columns.size}" class="faint">暂无填写了年龄段的样本</td></tr>`}</tbody>
            </table>
            <p class="faint" style="margin-top:6px">隐藏的比例不表示 0，也不参与补算。</p>`;
          btn.textContent = "收起分组";
        } catch (e) { handleErr(e); }
        finally { btn.disabled = false; }
      };
    });

    document.querySelectorAll("[data-session-review]").forEach((details) => {
      const body = details.querySelector(".session-review-body");
      let loading = false;
      let loaded = false;

      async function loadReview() {
        if (loading || loaded) return;
        loading = true;
        body.innerHTML = '<p class="muted" role="status">正在加载对话…</p>';
        try {
          const session = await API.session(details.dataset.sessionReview);
          const messages = session.messages || [];
          const reason = session.final_stance && session.final_reason?.trim()
            ? `<div class="session-review-reason"><strong>重新判断理由</strong><p>${esc(session.final_reason)}</p></div>` : "";
          body.innerHTML = messages.length
            ? `<div class="chat">${sessionMessagesHtml(messages)}</div>${reason}<div class="session-controls"><button type="button" class="btn btn-sm" data-export-review>导出 JSON</button></div>`
            : '<p class="muted">没有保留对话。</p>';
          const exportButton = body.querySelector("[data-export-review]");
          if (exportButton) exportButton.onclick = () => downloadSessionReview(session);
          loaded = true;
        } catch {
          body.innerHTML = '<p class="muted" role="status">加载对话失败。 <button type="button" class="btn btn-sm">重试</button></p>';
          const retry = body.querySelector("button");
          retry.onclick = loadReview;
          if (details.open) retry.focus();
        } finally {
          loading = false;
        }
      }

      details.addEventListener("toggle", () => {
        if (details.open) loadReview();
      });
    });

    // 删除未完成会话
    document.querySelectorAll("[data-del-session]").forEach((btn) => {
      btn.onclick = () => confirmModal("删除这场会话？", "未完成的判断会话及其对话将被删除，不可恢复。", "删除", async () => {
        await API.deleteSession(btn.dataset.delSession);
        toast("已删除");
        renderStats(sub).catch(handleErr);
      }, true);
    });
  }

  /* ================= 我的 ================= */
  async function pageMe() { return renderMe(""); }
  async function pageMeSub(sub) { return renderMe(sub); }
  async function renderMe(sub) {
    if (!S.user) {
      $app().innerHTML = `
        <div class="empty" style="padding:90px 20px">
          <div class="glyph">🌙</div>
          <p class="serif-title">请先登录</p>
          <a class="btn btn-primary" href="#/auth" style="margin-top:16px">去登录 / 注册</a>
        </div>`;
      return;
    }
    const [profile, settings, notifs] = await Promise.all([
      API.profile(), API.settings(), API.notifications(),
    ]);
    S.unread = notifs.unread;
    renderNav();

    const AGE_GROUPS = ["", "18-22", "23-30", "31-45", "46+"];
    const notifItem = (n) => `
      <div class="history-item" style="${n.read ? "opacity:.6" : ""}" ${n.ref_id ? `data-ref="${esc(n.ref_id)}" data-type="${esc(n.type)}"` : ""}>
        <div class="h-row">
          <span class="h-title" style="font-weight:${n.read ? 500 : 600}">${n.read ? "" : "🔔 "}${esc(n.title)}</span>
          <span class="faint">${fmtTime(n.created_at)}</span>
        </div>
        <div class="h-detail">${esc(n.content)}</div>
      </div>`;

    const profileCard = `
      <div class="card">
        <h3 class="card-title">个人资料</h3>
        <label class="field"><span>昵称</span><input type="text" id="pf-nick" maxlength="20" value="${esc(profile.nickname)}" /></label>
        <label class="field"><span>年龄段（选填，仅用于匿名分组统计）</span>
          <select id="pf-age">
            ${AGE_GROUPS.map((g) => `<option value="${g}" ${profile.age_group === g ? "selected" : ""}>${g || "不填写"}</option>`).join("")}
          </select>
        </label>
        <label class="field"><span>一句话签名（展示在观点墙）</span><input type="text" id="pf-bio" maxlength="200" value="${esc(profile.bio || "")}" /></label>
        <button class="btn btn-primary" id="pf-save">保存资料</button>
      </div>`;

    const privacyBody = `
      <div class="card">
        <div class="switch-row"><div class="info"><b>保存历史记录</b><p>允许保存你的判断会话与对话文本，可在「数据统计」回看。</p></div>
          <label class="switch"><input type="checkbox" id="sw-history" aria-label="保存历史记录" ${settings.allow_history ? "checked" : ""} /><span class="track"></span></label></div>
        <div class="switch-row"><div class="info"><b>加入匿名统计</b><p>允许你的判断（匿名）计入群体统计，样本不足时不展示百分比。</p></div>
          <label class="switch"><input type="checkbox" id="sw-stats" aria-label="加入匿名统计" ${settings.allow_stats ? "checked" : ""} /><span class="track"></span></label></div>
        <div class="switch-row"><div class="info"><b>生成个人周报</b><p>允许为你生成个人统计与周报。</p></div>
          <label class="switch"><input type="checkbox" id="sw-weekly" aria-label="生成个人周报" ${settings.allow_weekly ? "checked" : ""} /><span class="track"></span></label></div>
        <div class="switch-row"><div class="info"><b>辩论匹配成功</b><p>真人对手就座时提醒我</p></div>
          <label class="switch"><input type="checkbox" id="sw-match" ${settings.notify_match ? "checked" : ""} /><span class="track"></span></label></div>
        <div class="switch-row"><div class="info"><b>轮到我发言</b><p>人人辩论中对方发言后提醒我</p></div>
          <label class="switch"><input type="checkbox" id="sw-turn" ${settings.notify_turn ? "checked" : ""} /><span class="track"></span></label></div>
        <div class="switch-row"><div class="info"><b>新议题上线</b><p>有新议题发布时提醒我</p></div>
          <label class="switch"><input type="checkbox" id="sw-topic" ${settings.notify_topic ? "checked" : ""} /><span class="track"></span></label></div>
      </div>`;

    const accountBody = `
      <div class="card">
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          <button class="btn btn-danger" id="btn-purge">删除我的全部记录</button>
          <button class="btn btn-ghost" id="btn-logout">退出登录</button>
        </div>
        <p class="faint" style="margin-top:12px">「删除全部记录」无条件生效：会话、辩论、观点与通知将被立即清除，不受权限状态影响。</p>
      </div>`;

    const messagesBody = `
      <div class="card">
        ${notifs.items.length ? `
          ${notifs.items.map(notifItem).join("")}
          ${notifs.unread ? '<button class="btn btn-sm btn-ghost" id="read-all" style="margin-top:10px">全部标为已读</button>' : ""}`
        : '<div class="empty"><div class="glyph">🕊</div>还没有消息。</div>'}
      </div>`;

    const SUBS = {
      profile: { title: "个人资料", sub: "", body: profileCard },
      privacy: { title: "数据权限与消息提醒", sub: "控制匿名统计与各类提醒", body: privacyBody },
      account: { title: "数据与账户", sub: "", body: accountBody },
      messages: { title: `消息提醒${notifs.unread ? ` · ${notifs.unread} 条未读` : ""}`, sub: "", body: messagesBody },
    };

    if (sub && SUBS[sub]) {
      const s = SUBS[sub];
      $app().innerHTML = `
        <div class="subbar"><a class="back" href="#/me">返回</a></div>
        <div class="page-head"><h2 class="page-title">${s.title}</h2>${s.sub ? `<p class="page-sub">${esc(s.sub)}</p>` : ""}</div>
        ${s.body}`;
    } else {
      $app().innerHTML = `
        <div class="page-head display">
          <h2 class="page-title display">躬墨青简</h2>
        </div>
        <div class="card" style="display:flex;align-items:center;gap:14px">
          <div>
            <div class="serif-title">${esc(profile.nickname)}</div>
            <div class="faint" style="margin-top:3px">${esc(profile.bio || "还没有签名")}</div>
          </div>
        </div>
        ${S.user.is_admin ? `
        <a class="card admin-entry" href="#/admin" style="margin-top:14px">
          <div>
            <h3 class="card-title" style="margin-bottom:4px">议题管理</h3>
            <p class="muted" style="margin:0">审核、发布、下线议题，治理观点墙。</p>
          </div>
          <span class="admin-entry-go">前往 ›</span>
        </a>` : ""}
        <div class="jump-list" style="margin-top:14px">
          <a class="jump-item" href="#/me/profile"><span class="ji-main"><span class="ji-title">个人资料</span><span class="ji-sub">昵称 · 年龄段 · 签名</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/me/privacy"><span class="ji-main"><span class="ji-title">数据权限与消息提醒</span><span class="ji-sub">匿名统计与提醒开关</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/me/messages"><span class="ji-main"><span class="ji-title">消息提醒</span><span class="ji-sub">${notifs.unread ? `${notifs.unread} 条未读` : "全部已读"}</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/me/account"><span class="ji-main"><span class="ji-title">数据与账户</span><span class="ji-sub">删除记录 · 退出登录</span></span><span class="ji-go">›</span></a>
        </div>`;
    }

    const pfSave = document.getElementById("pf-save");
    if (pfSave) pfSave.onclick = async () => {
      try {
        const d = await API.patchProfile({
          nickname: document.getElementById("pf-nick").value.trim(),
          age_group: document.getElementById("pf-age").value,
          bio: document.getElementById("pf-bio").value.trim(),
        });
        S.user = d; API.store.user = d;
        toast("资料已保存", "ok");
        renderNav();
      } catch (e) { handleErr(e); }
    };

    const bindSetting = (id, body) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.onchange = async () => {
        if (el.disabled) return;
        const requested = el.checked;
        el.disabled = true;
        try {
          const r = await API.patchSettings(body(requested));
          const purged = r.purged || {};
          const cleaned = (purged.messages || 0) + (purged.sessions || 0) + (purged.debate_messages || 0);
          toast(cleaned > 0 ? `权限已更新：已清理 ${cleaned} 条对应数据` : "权限已更新", "ok");
        } catch (e) { handleErr(e); el.checked = !requested; }
        finally { el.disabled = false; }
      };
    };
    bindSetting("sw-history", (v) => ({ allow_history: v }));
    bindSetting("sw-stats", (v) => ({ allow_stats: v }));
    bindSetting("sw-weekly", (v) => ({ allow_weekly: v }));
    bindSetting("sw-match", (v) => ({ notify_match: v }));
    bindSetting("sw-turn", (v) => ({ notify_turn: v }));
    bindSetting("sw-topic", (v) => ({ notify_topic: v }));

    const btnLogout = document.getElementById("btn-logout");
    if (btnLogout) btnLogout.onclick = async () => {
      await API.logout();
      S.user = null; S.unread = 0;
      toast("已退出登录");
      location.hash = "#/";
      renderNav();
      route();
    };

    const btnPurge = document.getElementById("btn-purge");
    if (btnPurge) btnPurge.onclick = () =>
      confirmModal(
        "删除全部记录？",
        "你的全部判断会话、辩论、观点与通知将被立即删除，此操作不可恢复。",
        "确认删除",
        async () => {
          const r = await API.deleteAllRecords();
          const c = r.deleted || {};
          toast(`已删除：${c.sessions || 0} 场会话、${c.debates || 0} 场辩论、${c.opinions || 0} 条观点`, "ok");
        },
        true
      );

    const readAll = document.getElementById("read-all");
    if (readAll) {
      readAll.onclick = async () => {
        const r = await API.readNotifications({ all: true });
        S.unread = r.unread;
        renderNav();
        renderMe(sub).catch(handleErr);
      };
    }
    document.querySelectorAll("[data-ref]").forEach((item) => {
      item.style.cursor = "pointer";
      item.onclick = async () => {
        const ref = item.dataset.ref;
        const type = item.dataset.type;
        if (type === "topic") location.hash = `#/topic/${ref}`;
        else location.hash = `#/debate/${ref}`;
      };
    });
  }

  /* ================= 登录 / 注册 ================= */
  function pageAuth() {
    $app().innerHTML = `
      <div class="auth-shell">
        <div class="card auth-card">
          <div class="auth-tabs">
            <button class="on" data-tab="login">登录</button>
            <button data-tab="register">注册</button>
          </div>
          <div id="auth-body">
            <label class="field"><span>用户名</span><input type="text" id="au-name" maxlength="20" placeholder="字母、数字或下划线" /></label>
            <label class="field"><span>密码</span><input type="password" id="au-pass" placeholder="至少 6 位" /></label>
            <div id="au-extra" style="display:none">
              <label class="field"><span>昵称（选填）</span><input type="text" id="au-nick" maxlength="20" placeholder="观点墙与辩论席上展示的名字" /></label>
            </div>
            <button class="btn btn-primary btn-lg" id="au-go" style="width:100%">登录</button>
            <p class="faint" id="au-err" style="color:var(--danger);margin-top:10px"></p>
          </div>
          <div class="auth-quote">第一位注册的用户将自动成为管理员。</div>
        </div>
      </div>`;

    let mode = "login";
    const tabs = document.querySelectorAll(".auth-tabs button");
    tabs.forEach((b) => {
      b.onclick = () => {
        tabs.forEach((x) => x.classList.remove("on"));
        b.classList.add("on");
        mode = b.dataset.tab;
        document.getElementById("au-extra").style.display = mode === "register" ? "block" : "none";
        document.getElementById("au-go").textContent = mode === "register" ? "注册并进入" : "登录";
      };
    });
    document.getElementById("au-go").onclick = async () => {
      const err = document.getElementById("au-err");
      err.textContent = "";
      const username = document.getElementById("au-name").value.trim();
      const password = document.getElementById("au-pass").value;
      try {
        if (mode === "register") {
          const nickname = document.getElementById("au-nick").value.trim();
          const d = await API.register(username, password, nickname);
          toast(d.is_first_admin ? "欢迎！你是第一位用户，已自动成为管理员" : "注册成功，欢迎来到回声", "ok");
        } else {
          await API.login(username, password);
          toast("欢迎回来", "ok");
        }
        S.user = API.store.user;
        startBellPolling();
        location.hash = "#/";
        route();
      } catch (e) {
        err.textContent = e.message || "出错了";
      }
    };
    document.getElementById("au-pass").addEventListener("keydown", (e) => {
      if (e.key === "Enter") document.getElementById("au-go").click();
    });
  }

  /* ================= 议题管理（管理员） ================= */
  async function pageAdmin() { return renderAdmin(""); }
  async function pageAdminSub(sub) { return renderAdmin(sub); }
  async function renderAdmin(sub) {
    if (!S.user) { location.hash = "#/auth"; return; }
    if (!S.user.is_admin) {
      $app().innerHTML = `<div class="empty" style="padding:90px 20px"><div class="glyph">🔒</div>
        <p class="serif-title">议题管理仅管理员可见</p>
        <p class="muted">管理员为第一位注册的用户。</p></div>`;
      return;
    }
    const [topics, logs, users] = await Promise.all([API.adminTopics(), API.adminLogs(), API.adminUsers()]);
    const statusChip = { published: "chip-support", draft: "chip", offline: "chip-oppose" };

    const topicsCard = `
      <div class="card">
        <h3 class="card-title">议题（${topics.length}）</h3>
        <table class="list">
          <thead><tr><th>议题</th><th>状态</th><th>版本</th><th>审核人</th><th style="width:210px">操作</th></tr></thead>
          <tbody>
            ${topics.map((t) => `
              <tr>
                <td><b>${esc(t.title)}</b><div class="faint">${esc(t.id)} · ${esc(DOMAIN_NAMES[t.domain] || t.domain)}</div></td>
                <td><span class="chip ${statusChip[t.status] || "chip"}">${t.status === "published" ? "已发布" : t.status === "draft" ? "草稿" : "已下线"}</span></td>
                <td>v${t.version}</td>
                <td class="faint">${esc(t.reviewer || "—")}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-sm" data-edit="${esc(t.id)}">编辑</button>
                    ${t.status !== "published" ? `<button class="btn btn-sm btn-primary" data-pub="${esc(t.id)}">发布</button>` : `<button class="btn btn-sm btn-danger" data-off="${esc(t.id)}">下线</button>`}
                  </div>
                  ${t.status === "offline" && t.offline_reason ? `<div class="faint" style="margin-top:4px">原因：${esc(t.offline_reason)}</div>` : ""}
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
        <button class="btn" id="new-topic" style="margin-top:14px">+ 新建草稿议题</button>
        <div id="new-topic-form" style="display:none;margin-top:16px">
          <p class="faint" id="nt-mode" style="margin:0 0 10px">新建草稿议题</p>
          <div class="grid grid-2">
            <label class="field"><span>议题 ID（英文）</span><input type="text" id="nt-id" placeholder="如 campus-camera" /></label>
            <label class="field"><span>领域</span>
              <select id="nt-domain"><option value="ai">AI 与治理</option><option value="tech">科技与知识</option><option value="society">社会与规则</option><option value="daily">日常与校园</option></select>
            </label>
          </div>
          <label class="field"><span>标题</span><input type="text" id="nt-title" /></label>
          <label class="field"><span>摘要</span><input type="text" id="nt-summary" /></label>
          <label class="field"><span>情境与背景</span><textarea id="nt-context"></textarea></label>
          <label class="field"><span>内容明细 JSON（可选：facts / opinions / hypotheses / stakeholders / sources / related_topic_ids）</span><textarea id="nt-detail" style="min-height:130px;font-family:monospace;font-size:12px"></textarea></label>
          <p class="faint">已发布议题保存修改后仍保持发布，版本号 +1 并写入审核日志。</p>
          <button class="btn btn-primary" id="nt-save">保存草稿</button>
        </div>
      </div>`;

    const moderationBody = `
      <div class="card">
        <label class="field"><span>选择议题查看观点</span>
          <select id="mod-topic">${topics.filter((t) => t.status !== "draft").map((t) => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")}</select>
        </label>
        <button class="btn btn-sm" id="mod-load">加载观点</button>
        <div id="mod-list" style="margin-top:12px"></div>
      </div>`;

    const logsBody = `
      <div class="grid grid-2">
        <div class="card">
          <h3 class="card-title">审核日志</h3>
          <table class="list">
            <thead><tr><th>时间</th><th>议题</th><th>动作</th><th>审核人</th></tr></thead>
            <tbody>${logs.map((l) => `
              <tr><td class="faint">${fmtTime(l.created_at)}</td><td>${esc(l.topic_id)}</td>
              <td><span class="chip chip-violet">${esc(l.action)}</span></td><td class="faint">${esc(l.reviewer)}</td></tr>`).join("") || '<tr><td colspan="4" class="faint">暂无日志</td></tr>'}</tbody>
          </table>
        </div>
        <div class="card">
          <h3 class="card-title">用户（${users.length}）</h3>
          <table class="list">
            <thead><tr><th>用户</th><th>年龄段</th><th>角色</th><th>注册</th></tr></thead>
            <tbody>${users.map((u) => `
              <tr><td>${esc(u.nickname)}<div class="faint">@${esc(u.username)}</div></td>
              <td>${esc(u.age_group || "—")}</td>
              <td>${u.is_admin ? '<span class="badge-admin">管理员</span>' : "用户"}</td>
              <td class="faint">${fmtTime(u.created_at)}</td></tr>`).join("")}</tbody>
          </table>
        </div>
      </div>`;

    const SUBS = {
      moderation: { title: "观点墙治理", sub: "按议题查看并隐藏观点", body: moderationBody },
      logs: { title: "审核日志与用户", sub: `日志 ${logs.length} 条 · 用户 ${users.length}`, body: logsBody },
    };

    if (sub && SUBS[sub]) {
      const s = SUBS[sub];
      $app().innerHTML = `
        <div class="subbar"><a class="back" href="#/admin">返回</a></div>
        <div class="page-head"><h2 class="page-title">${s.title}</h2>${s.sub ? `<p class="page-sub">${esc(s.sub)}</p>` : ""}</div>
        ${s.body}`;
    } else {
      $app().innerHTML = `
        <div class="page-head display">
          <h2 class="page-title display">议题管理</h2>
          <p class="page-sub">议题须经人工审核后发布；下线与操作均记录日志。</p>
        </div>
        ${topicsCard}
        <div class="jump-list" style="margin-top:18px">
          <a class="jump-item" href="#/admin/moderation"><span class="ji-main"><span class="ji-title">观点墙治理</span><span class="ji-sub">查看并隐藏观点</span></span><span class="ji-go">›</span></a>
          <a class="jump-item" href="#/admin/logs"><span class="ji-main"><span class="ji-title">审核日志与用户</span><span class="ji-sub">日志 ${logs.length} 条 · 用户 ${users.length}</span></span><span class="ji-go">›</span></a>
        </div>`;
    }

    document.querySelectorAll("[data-pub]").forEach((btn) => {
      btn.onclick = () => {
        const mask = modal(`
          <h3 style="margin:0 0 6px">发布议题</h3>
          <p class="muted" style="margin:0 0 16px">确认内容已经人工复核：事实分层、来源可用、立场恰好为两项。</p>
          <label class="field"><span>审核人</span><input type="text" id="pub-reviewer" value="${esc(S.user.nickname)}" /></label>
          <label class="field"><span>审核备注</span><textarea id="pub-note" placeholder="复核要点"></textarea></label>
          <div style="display:flex;gap:10px;justify-content:flex-end">
            <button class="btn btn-ghost" data-x="c">取消</button>
            <button class="btn btn-primary" data-x="ok">确认发布</button>
          </div>`);
        mask.querySelector('[data-x="c"]').onclick = () => mask.remove();
        mask.querySelector('[data-x="ok"]').onclick = async () => {
          try {
            await API.adminPublish(btn.dataset.pub, mask.querySelector("#pub-reviewer").value.trim() || S.user.nickname, mask.querySelector("#pub-note").value.trim());
            mask.remove();
            toast("已发布，用户将收到上新提醒", "ok");
            renderAdmin(sub).catch(handleErr);
          } catch (e) { toast(e.message, "err"); }
        };
      };
    });
    document.querySelectorAll("[data-off]").forEach((btn) => {
      btn.onclick = () => {
        const mask = modal(`
          <h3 style="margin:0 0 6px">下线议题</h3>
          <p class="muted" style="margin:0 0 16px">下线后新会话与辩论将被拒绝，已有用户仍可删除自己的记录。</p>
          <label class="field"><span>下线原因（将展示给用户）</span><textarea id="off-reason" placeholder="如：发现事实表述错误，修复后重新上线"></textarea></label>
          <div style="display:flex;gap:10px;justify-content:flex-end">
            <button class="btn btn-ghost" data-x="c">取消</button>
            <button class="btn btn-danger" data-x="ok">确认下线</button>
          </div>`);
        mask.querySelector('[data-x="c"]').onclick = () => mask.remove();
        mask.querySelector('[data-x="ok"]').onclick = async () => {
          try {
            await API.adminOffline(btn.dataset.off, S.user.nickname, mask.querySelector("#off-reason").value.trim() || "管理员下线");
            mask.remove();
            toast("已下线", "ok");
            renderAdmin(sub).catch(handleErr);
          } catch (e) { toast(e.message, "err"); }
        };
      };
    });
    const formEl = document.getElementById("new-topic-form");
    const modeEl = document.getElementById("nt-mode");
    const idEl = document.getElementById("nt-id");
    const detailEl = document.getElementById("nt-detail");
    let editId = null;
    const openCreate = () => {
      editId = null;
      modeEl.textContent = "新建草稿议题";
      idEl.disabled = false;
      idEl.value = "";
      document.getElementById("nt-title").value = "";
      document.getElementById("nt-domain").value = "ai";
      document.getElementById("nt-summary").value = "";
      document.getElementById("nt-context").value = "";
      detailEl.value = "";
      document.getElementById("nt-save").textContent = "保存草稿";
      formEl.style.display = "block";
      formEl.scrollIntoView({ behavior: "smooth", block: "center" });
    };
    const openEdit = async (tid) => {
      try {
        const d = await API.adminTopic(tid);
        editId = tid;
        const statusName = d.status === "published" ? "已发布" : d.status === "draft" ? "草稿" : "已下线";
        modeEl.textContent = `编辑议题：${d.title}（v${d.version}，${statusName}）`;
        idEl.disabled = true;
        idEl.value = d.id;
        document.getElementById("nt-title").value = d.title || "";
        document.getElementById("nt-domain").value = d.domain || "ai";
        document.getElementById("nt-summary").value = d.summary || "";
        document.getElementById("nt-context").value = d.context || "";
        detailEl.value = JSON.stringify({
          facts: d.facts || [],
          opinions: d.opinions || [],
          hypotheses: d.hypotheses || [],
          stakeholders: d.stakeholders || [],
          sources: d.sources || [],
          related_topic_ids: d.related_topic_ids || [],
        }, null, 2);
        document.getElementById("nt-save").textContent = "保存修改";
        formEl.style.display = "block";
        formEl.scrollIntoView({ behavior: "smooth", block: "center" });
      } catch (e) { toast(e.message, "err"); }
    };
    if (document.getElementById("new-topic")) document.getElementById("new-topic").onclick = openCreate;
    document.querySelectorAll("[data-edit]").forEach((btn) => {
      btn.onclick = () => openEdit(btn.dataset.edit);
    });
    if (document.getElementById("nt-save")) document.getElementById("nt-save").onclick = async () => {
      try {
        const body = {
          id: idEl.value.trim(),
          title: document.getElementById("nt-title").value.trim(),
          domain: document.getElementById("nt-domain").value,
          summary: document.getElementById("nt-summary").value.trim(),
          context: document.getElementById("nt-context").value.trim(),
        };
        // 编辑未提供选项设置：省略该字段，由后端沿用现有选项（含自动追加的暂不判断）。
        if (!editId) body.options = [
          { key: "support", label: "支持" },
          { key: "oppose", label: "反对" },
        ];
        const raw = detailEl.value.trim();
        if (raw) {
          const extra = JSON.parse(raw);
          for (const k of ["facts", "opinions", "hypotheses", "stakeholders", "sources", "related_topic_ids"]) {
            if (extra[k] !== undefined) body[k] = extra[k];
          }
        }
        if (editId) {
          const r = await API.adminUpdateTopic(editId, body);
          const statusName = r.status === "published" ? "发布" : r.status === "draft" ? "草稿" : "下线";
          toast(`已保存修改（v${r.version}），状态保持${statusName}`, "ok");
        } else {
          await API.adminCreateTopic(body);
          toast("草稿已创建，请复核后发布", "ok");
        }
        renderAdmin("").catch(handleErr);
      } catch (e) { toast(e.message || "保存失败：请检查内容明细 JSON 格式", "err"); }
    };
    if (document.getElementById("mod-load")) document.getElementById("mod-load").onclick = async () => {
      const tid = document.getElementById("mod-topic").value;
      const list = document.getElementById("mod-list");
      try {
        const ops = await API.topicOpinions(tid);
        list.innerHTML = ops.length ? ops.map((o) => `
          <div class="history-item">
            <div class="h-row"><span class="h-title" style="font-weight:500">${esc(o.content)}</span><span class="faint">♡ ${o.likes} · ${esc(o.author_nickname)}</span>
            <button class="btn btn-sm btn-danger" data-hide="${o.id}">隐藏</button></div>
          </div>`).join("") : '<p class="faint">该议题观点墙暂无内容。</p>';
        list.querySelectorAll("[data-hide]").forEach((b) => {
          b.onclick = async () => {
            try {
              await API.adminHideOpinion(Number(b.dataset.hide), S.user.nickname, "管理员隐藏");
              toast("已隐藏", "ok");
              document.getElementById("mod-load").click();
            } catch (e) { toast(e.message, "err"); }
          };
        });
      } catch (e) { toast(e.message, "err"); }
    };
  }

  /* ---------------- 启动 ---------------- */
  window.addEventListener("hashchange", route);
  if (S.user) {
    // 恢复会话时校验令牌有效性
    API.me()
      .then((u) => { S.user = u; API.store.user = u; startBellPolling(); route(); })
      .catch(() => { API.store.token = ""; API.store.user = null; S.user = null; route(); });
  } else {
    route();
  }
})();
