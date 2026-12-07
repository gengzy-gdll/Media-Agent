/* 回声 · API 层（v2：账户令牌认证） */
(function () {
  const TOKEN_KEY = "echo_token";

  const store = {
    get token() { return localStorage.getItem(TOKEN_KEY) || ""; },
    set token(v) { v ? localStorage.setItem(TOKEN_KEY, v) : localStorage.removeItem(TOKEN_KEY); },
    get user() {
      try { return JSON.parse(localStorage.getItem("echo_user") || "null"); } catch { return null; }
    },
    set user(v) { v ? localStorage.setItem("echo_user", JSON.stringify(v)) : localStorage.removeItem("echo_user"); },
  };

  async function request(method, path, body) {
    const headers = { "Content-Type": "application/json" };
    if (store.token) headers["X-Auth-Token"] = store.token;
    const res = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const err = new Error((data && data.detail) || `请求失败（${res.status}）`);
      err.status = res.status;
      err.detail = data && data.detail;
      throw err;
    }
    return data;
  }

  const api = {
    store,
    get: (p) => request("GET", p),
    post: (p, b) => request("POST", p, b || {}),
    put: (p, b) => request("PUT", p, b || {}),
    patch: (p, b) => request("PATCH", p, b || {}),
    del: (p) => request("DELETE", p),

    /* ---- 认证 ---- */
    async register(username, password, nickname) {
      const d = await api.post("/api/auth/register", { username, password, nickname });
      store.token = d.token; store.user = d.user;
      return d;
    },
    async login(username, password) {
      const d = await api.post("/api/auth/login", { username, password });
      store.token = d.token; store.user = d.user;
      return d;
    },
    async logout() {
      try { await api.post("/api/auth/logout"); } catch { /* 令牌无效也算登出 */ }
      store.token = ""; store.user = null;
    },
    me: () => api.get("/api/auth/me"),

    /* ---- 议题 ---- */
    topics: (domain) => api.get("/api/topics" + (domain ? `?domain=${domain}` : "")),
    topic: (id) => api.get(`/api/topics/${id}`),
    topicOpinions: (id) => api.get(`/api/topics/${id}/opinions`),
    shareOpinion: (id, content) => api.post(`/api/topics/${id}/opinions`, { content }),
    likeOpinion: (oid) => api.post(`/api/topics/opinions/${oid}/like`),

    /* ---- 会话 ---- */
    createSession: (topicId, opts) => api.post("/api/sessions", { topic_id: topicId, ...opts }),
    session: (id) => api.get(`/api/sessions/${id}`),
    patchSession: (id, body) => api.patch(`/api/sessions/${id}`, body),
    judgment: (id, stance, reason) => api.post(`/api/sessions/${id}/judgment`, { stance, reason }),
    sessionMessage: (id, text) => api.post(`/api/sessions/${id}/messages`, { text }),
    sessionSkip: (id, action) => api.post(`/api/sessions/${id}/skip`, { action }),
    rejudgment: (id, stance, reason, certainty) =>
      api.post(`/api/sessions/${id}/rejudgment`, { stance, reason, certainty_shift: certainty || "" }),
    finishSession: (id) => api.post(`/api/sessions/${id}/finish`),
    deleteSession: (id) => api.del(`/api/sessions/${id}`),

    /* ---- 辩论 ---- */
    createDebate: (body) => api.post("/api/debates", body),
    pollLobby: (id) => api.get(`/api/debates/lobby/${id}`),
    cancelLobby: (id) => api.del(`/api/debates/lobby/${id}`),
    lobbyToAgent: (id, opts) => api.post(`/api/debates/lobby/${id}/to-agent`, opts || {}),
    debate: (id) => api.get(`/api/debates/${id}`),
    debateMessage: (id, content) => api.post(`/api/debates/${id}/messages`, { content }),
    finishDebate: (id, reason) => api.post(`/api/debates/${id}/finish`, { reason }),
    requestExtension: (id, minutes) => api.post(`/api/debates/${id}/extend`, { minutes }),
    answerExtension: (id, accept) => api.post(`/api/debates/${id}/extend/answer`, { accept }),
    stanceAfter: (id, stance, certainty) =>
      api.post(`/api/debates/${id}/stance-after`, { stance, certainty_shift: certainty || "" }),
    shareDebateArgument: (id, content) => api.post(`/api/debates/${id}/share`, { content }),

    /* ---- 我的 ---- */
    profile: () => api.get("/api/me/profile"),
    patchProfile: (body) => api.patch("/api/me/profile", body),
    settings: () => api.get("/api/me/settings"),
    patchSettings: (body) => api.patch("/api/me/settings", body),
    notifications: () => api.get("/api/me/notifications"),
    readNotifications: (body) => api.post("/api/me/notifications/read", body),
    deleteAllRecords: () => api.del("/api/me/records"),

    /* ---- 统计 ---- */
    topicStats: (id, groupBy) =>
      api.get(`/api/stats/topics/${id}` + (groupBy ? `?group_by=${groupBy}` : "")),
    myStats: () => api.get("/api/stats/me"),
    legacyStats: (id) => api.get(`/api/statistics/${id}`),

    /* ---- 管理 ---- */
    adminTopics: () => api.get("/api/admin/topics"),
    adminCreateTopic: (body) => api.post("/api/admin/topics", body),
    adminTopic: (id) => api.get(`/api/admin/topics/${id}`),
    adminUpdateTopic: (id, body) => api.put(`/api/admin/topics/${id}`, body),
    adminPublish: (id, reviewer, note) => api.post(`/api/admin/topics/${id}/publish`, { reviewer, note }),
    adminOffline: (id, reviewer, reason) => api.post(`/api/admin/topics/${id}/offline`, { reviewer, reason }),
    adminHideOpinion: (id, reviewer, note) => api.post(`/api/admin/opinions/${id}/hide`, { reviewer, note }),
    adminLogs: () => api.get("/api/admin/review-logs"),
    adminUsers: () => api.get("/api/admin/users"),
  };

  window.API = api;
})();
