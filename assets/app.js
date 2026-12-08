(() => {
  "use strict";

  const PAGE_SIZE = 24;
  const ARTICLE_BATCH = 80;

  const TYPE_META = {
    "قانون": { cls: "type-law", dot: "#10b981" },
    "مقرره": { cls: "type-reg", dot: "#06b6d4" },
    "آیین‌نامه": { cls: "type-reg", dot: "#06b6d4" },
    "تصویب‌نامه": { cls: "type-reg", dot: "#0891b2" },
    "رویه قضایی": { cls: "type-proc", dot: "#6366f1" },
    "رأی": { cls: "type-ruling", dot: "#a855f7" },
    "رأی وحدت رویه": { cls: "type-ruling", dot: "#9333ea" },
    "رأی هیأت عمومی دیوان عدالت اداری": { cls: "type-ruling", dot: "#a855f7" },
    "رأی هیأت تخصصی دیوان عدالت اداری": { cls: "type-ruling", dot: "#c084fc" },
    "نشست قضائی": { cls: "type-neshast", dot: "#f59e0b" },
    "نظر": { cls: "type-opinion", dot: "#f43f5e" },
    "نظریه مشورتی": { cls: "type-opinion", dot: "#f43f5e" },
    "نظر رئیس مجلس": { cls: "type-opinion", dot: "#e11d48" },
    "لایحه": { cls: "type-other", dot: "#64748b" },
    "سایر": { cls: "type-other", dot: "#64748b" },
  };

  const TYPE_ORDER = ["قانون", "مقرره", "رویه قضایی", "رأی", "نشست قضائی", "نظر", "سایر"];
  const faNum = new Intl.NumberFormat("fa-IR");
  const faCollator = new Intl.Collator("fa");

  const state = {
    docs: [],
    countsByType: {},
    siteTotal: 0,
    serverFullTextAvailable: false,
    fulltextHits: null, // Map<id, article_hits[]> when searchMode === 'fulltext' && query !== ''
    selectedType: "",
    selectedSubtype: "",
    selectedTopic: "",
    selectedAuthority: "",
    onlyFullText: false,
    query: "",
    topicFilterQuery: "",
    searchMode: "meta", // 'meta' | 'fulltext'
    sortBy: "approved_desc",
    viewMode: "cards", // 'cards' | 'table'
    page: 1,
    filtered: [],
    activeDoc: null,
    activeDocPayload: null,
    readerRequest: null,
    readerQuery: "",
    readerShownCount: ARTICLE_BATCH,
  };

  const el = (id) => document.getElementById(id);

  function fmtNum(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
    return faNum.format(Number(n));
  }

  function toFaDigits(str) {
    return String(str ?? "").replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
  }

  function normFa(str) {
    return String(str ?? "")
      .replace(/ي/g, "ی")
      .replace(/ك/g, "ک")
      .replace(/ة/g, "ه")
      .replace(/\u200c/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function highlightText(rawText, query) {
    const safe = escapeHtml(rawText);
    const q = normFa(query);
    if (!q) return safe;
    const terms = q.split(" ").filter((t) => t.length >= 2);
    if (!terms.length) return safe;

    // Build regex tolerant of Arabic/Persian Yeh & Kaf variants
    const patterns = terms.map((t) =>
      t
        .replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
        .replace(/ی/g, "[یي]")
        .replace(/ک/g, "[کك]")
    );
    try {
      const rx = new RegExp(`(${patterns.join("|")})`, "gi");
      return safe.replace(rx, "<mark>$1</mark>");
    } catch {
      return safe;
    }
  }

  function getDocTopics(doc) {
    const list = [];
    const add = (v) => {
      if (typeof v === "string" && v.trim()) {
        const clean = v.trim();
        if (!list.includes(clean)) list.push(clean);
      } else if (v && typeof v === "object" && v.title) {
        const clean = String(v.title).trim();
        if (clean && !list.includes(clean)) list.push(clean);
      }
    };
    // Prefer specific topics over generic 'قراردادها' bucket when specific ones exist
    (doc.topics || []).forEach((t) => {
      const label = typeof t === "string" ? t.trim() : t && t.title ? String(t.title).trim() : "";
      if (label && label !== "قراردادها") add(label);
    });
    if (!list.length && doc.subject) {
      add(doc.subject);
    } else if (doc.subject && doc.subject !== "قراردادها") {
      add(doc.subject);
    }
    return list;
  }

  function typeMeta(typeName) {
    return TYPE_META[typeName] || TYPE_META["سایر"];
  }

  // ------------------------------------------------------------------
  // Theme
  // ------------------------------------------------------------------
  function initTheme() {
    const saved = localStorage.getItem("datta_theme");
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const theme = saved || (prefersDark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme", theme);
    el("themeToggleBtn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", cur);
      localStorage.setItem("datta_theme", cur);
    });
  }

  // ------------------------------------------------------------------
  // Data Loading
  // ------------------------------------------------------------------
  async function loadData() {
    try {
      const [metaRes, countsRes, healthRes] = await Promise.all([
        fetch("./data/index/meta.json", { cache: "no-cache" }).catch(() => null),
        fetch("./data/counts.json", { cache: "no-cache" }).catch(() => null),
        fetch("./api/health", { cache: "no-cache" }).catch(() => null),
      ]);

      let rawDocs = [];
      if (metaRes && metaRes.ok) {
        const meta = await metaRes.json();
        const parts = meta.parts || [];
        const loadingP = el("loadingState").querySelector("p");
        if (loadingP && meta.total) {
          loadingP.textContent = `در حال بارگذاری فهرست ${fmtNum(meta.total)} سند کرال‌شده...`;
        }
        const chunks = await Promise.all(
          parts.map((p) => fetch(`./data/index/${encodeURIComponent(p)}`, { cache: "no-cache" }).then((r) => r.json()))
        );
        for (const ch of chunks) {
          for (let i = 0; i < ch.length; i++) rawDocs.push(ch[i]);
        }
      } else {
        const manifestRes = await fetch("./data/manifest.json", { cache: "no-cache" });
        if (!manifestRes.ok) {
          throw new Error(`HTTP ${manifestRes.status}`);
        }
        rawDocs = await manifestRes.json();
      }

      state.docs = rawDocs.map((d) => {
        const topics = getDocTopics(d);
        const safeId = d.safe_id || String(d.id || "").replace(/[/:]/g, "_");
        return {
          ...d,
          safe_id: safeId,
          _topics: topics,
          _searchBlob: normFa(
            [d.title, d.type, d.document_subtype, d.subject, topics.join(" "), d.approval_authority, d.excerpt, d.id]
              .filter(Boolean)
              .join(" ")
          ),
        };
      });

      if (countsRes && countsRes.ok) {
        const c = await countsRes.json();
        state.countsByType = c.counts_by_type || {};
        state.siteTotal = c.total || Object.values(state.countsByType).reduce((a, b) => a + b, 0);
      } else {
        // Fallback known datta.ir corpus totals
        state.countsByType = {
          "رویه قضایی": 25413,
          "رأی": 15317,
          "مقرره": 13662,
          "نشست قضائی": 7532,
          "نظر": 2772,
          "قانون": 1703,
          "سایر": 465,
        };
        state.siteTotal = 66864;
      }

      if (healthRes && healthRes.ok) {
        const h = await healthRes.json().catch(() => ({}));
        state.serverFullTextAvailable = Boolean(h && h.ok);
      }

      el("loadingState").classList.add("hidden");
      populateSubtypeAndAuthorityDropdowns();
      renderKPIs();
      renderTypeStrip();
      renderTopicsSidebar();
      applyFilters();
      const requestedId = new URLSearchParams(window.location.search).get("doc");
      const requestedDoc = requestedId && state.docs.find((d) => d.id === requestedId);
      if (requestedDoc) openReader(requestedDoc);
    } catch (err) {
      el("loadingState").innerHTML = `
        <h3>خطا در خواندن داده‌های کرال‌شده</h3>
        <p>فایل <code>data/manifest.json</code> در دسترس نیست (${escapeHtml(err.message)}).</p>
      `;
    }
  }

  // ------------------------------------------------------------------
  // Overview & Sidebar Renderers
  // ------------------------------------------------------------------
  function renderKPIs() {
    const totalCrawled = state.docs.length;
    const fullTextCount = state.docs.filter((d) =>
      d.has_local_doc !== undefined ? d.has_local_doc : d.has_full_text !== false
    ).length;
    const totalArticles = state.docs.reduce((acc, d) => acc + (Number(d.article_count) || 0), 0);
    const avgArticles = totalCrawled ? Math.round(totalArticles / totalCrawled) : 0;

    const typesSet = new Set(state.docs.map((d) => d.type).filter(Boolean));
    const topicsSet = new Set();
    const authSet = new Set();
    let newestFetch = "";

    for (const d of state.docs) {
      d._topics.forEach((t) => topicsSet.add(t));
      if (d.approval_authority) authSet.add(d.approval_authority);
      if (d.fetched_at && d.fetched_at > newestFetch) newestFetch = d.fetched_at;
    }

    el("kpiCrawled").textContent = `${fmtNum(totalCrawled)} سند`;
    el("kpiFullTextFoot").textContent = `${fmtNum(fullTextCount)} سند با متن کامل مواد آماده مطالعه`;

    el("kpiTotalSite").textContent = `${fmtNum(state.siteTotal)} سند`;
    el("kpiCoverageFoot").textContent = `تفکیک‌شده در ${fmtNum(Object.keys(state.countsByType).length)} طبقه اصلی`;

    el("kpiArticles").textContent = `${fmtNum(totalArticles)} ماده/بند`;
    el("kpiAvgArticlesFoot").textContent = `میانگین ${fmtNum(avgArticles)} واحد متنی در هر سند`;

    el("kpiDiversity").textContent = `${fmtNum(typesSet.size)} نوع · ${fmtNum(topicsSet.size)} موضوع`;
    el("kpiAuthoritiesFoot").textContent = authSet.size
      ? `از ${fmtNum(authSet.size)} مرجع تصویب و صدور`
      : "استخراج مستقیم از API داتا";

    if (newestFetch) {
      const dateOnly = newestFetch.slice(0, 16).replace("T", " ");
      el("syncBadge").textContent = `آخرین کرال: ${toFaDigits(dateOnly)} UTC`;
    } else {
      el("syncBadge").textContent = `${fmtNum(totalCrawled)} سند آماده نمایش`;
    }
  }

  function renderTypeStrip() {
    const crawledByType = {};
    for (const d of state.docs) {
      const t = d.type || "سایر";
      crawledByType[t] = (crawledByType[t] || 0) + 1;
    }

    const crawledTypes = Object.entries(crawledByType)
      .filter(([, cnt]) => cnt > 0)
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "fa"))
      .map(([t]) => t);
    const allTypes = crawledTypes.length ? crawledTypes : TYPE_ORDER;

    const cards = [
      `<button type="button" class="type-pill-card ${state.selectedType === "" ? "active" : ""}" data-type="">
        <div class="type-pill-head">
          <span class="type-pill-name"><span class="type-dot" style="background:var(--accent)"></span>همه اسناد</span>
          <span class="type-pill-count">${fmtNum(state.docs.length)}</span>
        </div>
        <span class="type-pill-sub">از ${fmtNum(state.siteTotal)} سند در سامانه</span>
      </button>`,
    ];

    for (const t of allTypes) {
      const crawled = crawledByType[t] || 0;
      const siteCount = state.countsByType[t];
      const meta = typeMeta(t);
      const active = state.selectedType === t ? "active" : "";
      cards.push(`
        <button type="button" class="type-pill-card ${active}" data-type="${escapeHtml(t)}">
          <div class="type-pill-head">
            <span class="type-pill-name">
              <span class="type-dot" style="background:${meta.dot}"></span>${escapeHtml(t)}
            </span>
            <span class="type-pill-count">${fmtNum(crawled)}</span>
          </div>
          <span class="type-pill-sub">${
            siteCount ? `از ${fmtNum(siteCount)} در داتا` : "کرال‌شده"
          }</span>
        </button>
      `);
    }

    const container = el("typeStrip");
    container.innerHTML = cards.join("");
    container.querySelectorAll(".type-pill-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.getAttribute("data-type") || "";
        state.selectedType = state.selectedType === val ? "" : val;
        state.page = 1;
        renderTypeStrip();
        renderTopicsSidebar();
        applyFilters();
      });
    });
  }

  function renderTopicsSidebar() {
    const counts = new Map();
    const subset = state.selectedType
      ? state.docs.filter((d) => d.type === state.selectedType)
      : state.docs;

    for (const d of subset) {
      for (const t of d._topics) {
        counts.set(t, (counts.get(t) || 0) + 1);
      }
    }

    const allSorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "fa"));
    el("topicTotalBadge").textContent = fmtNum(allSorted.length);

    const q = normFa(state.topicFilterQuery);
    const visible = q ? allSorted.filter(([name]) => normFa(name).includes(q)) : allSorted;

    const listEl = el("topicList");
    if (!visible.length) {
      listEl.innerHTML = `<div class="micro-hint" style="padding:8px">موضوعی یافت نشد</div>`;
      return;
    }

    listEl.innerHTML = visible
      .slice(0, 120)
      .map(
        ([name, count]) => `
        <button type="button" class="topic-item ${state.selectedTopic === name ? "active" : ""}" data-topic="${escapeHtml(name)}">
          <span>${escapeHtml(name)}</span>
          <span class="topic-item-count">${fmtNum(count)}</span>
        </button>
      `
      )
      .join("");

    listEl.querySelectorAll(".topic-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.getAttribute("data-topic") || "";
        state.selectedTopic = state.selectedTopic === t ? "" : t;
        state.page = 1;
        renderTopicsSidebar();
        applyFilters();
      });
    });
  }

  function populateSubtypeAndAuthorityDropdowns() {
    const subCounts = new Map();
    const authCounts = new Map();
    for (const d of state.docs) {
      if (d.document_subtype) {
        subCounts.set(d.document_subtype, (subCounts.get(d.document_subtype) || 0) + 1);
      }
      if (d.approval_authority) {
        authCounts.set(d.approval_authority, (authCounts.get(d.approval_authority) || 0) + 1);
      }
    }

    const subSorted = Array.from(subCounts.entries()).sort((a, b) => b[1] - a[1]);
    el("subtypeSelect").innerHTML =
      `<option value="">همه زیرنوع‌ها (${fmtNum(subSorted.length)})</option>` +
      subSorted
        .map(
          ([sub, cnt]) =>
            `<option value="${escapeHtml(sub)}">${escapeHtml(sub)} (${fmtNum(cnt)})</option>`
        )
        .join("");

    const authSorted = Array.from(authCounts.entries()).sort((a, b) => b[1] - a[1]);
    const authWrap = el("authorityFilterWrap");
    if (!authSorted.length) {
      authWrap.classList.add("hidden");
    } else {
      authWrap.classList.remove("hidden");
      el("authoritySelect").innerHTML =
        `<option value="">همه مراجع تصویب (${fmtNum(authSorted.length)})</option>` +
        authSorted
          .map(
            ([auth, cnt]) =>
              `<option value="${escapeHtml(auth)}">${escapeHtml(auth)} (${fmtNum(cnt)})</option>`
          )
          .join("");
    }
  }

  // ------------------------------------------------------------------
  // Filtering, Full-text Search & Sorting
  // ------------------------------------------------------------------
  let searchTimer = null;

  async function triggerSearchAndFilter() {
    const q = state.query.trim();
    if (state.searchMode === "fulltext" && q.length >= 2 && state.serverFullTextAvailable) {
      el("resultsCountText").textContent = "در حال جستجو در متن کامل مواد...";
      try {
        const res = await fetch(`./api/search?q=${encodeURIComponent(q)}&limit=200`);
        if (res.ok) {
          const payload = await res.json();
          const map = new Map();
          for (const m of payload.matches || []) {
            map.set(m.id, m.article_hits || []);
          }
          state.fulltextHits = map;
        } else {
          state.fulltextHits = null;
        }
      } catch {
        state.fulltextHits = null;
      }
    } else {
      state.fulltextHits = null;
    }
    applyFilters();
  }

  function applyFilters() {
    const qNorm = normFa(state.query);
    const terms = qNorm ? qNorm.split(" ").filter(Boolean) : [];

    const result = state.docs.filter((doc) => {
      if (state.selectedType && doc.type !== state.selectedType) return false;
      if (state.selectedSubtype && doc.document_subtype !== state.selectedSubtype) return false;
      if (state.selectedTopic && !doc._topics.includes(state.selectedTopic)) return false;
      if (state.selectedAuthority && doc.approval_authority !== state.selectedAuthority) return false;
      if (state.onlyFullText) {
        const hasLocal = doc.has_local_doc !== undefined ? doc.has_local_doc : doc.has_full_text !== false;
        if (!hasLocal) return false;
      }

      if (terms.length) {
        if (state.searchMode === "fulltext" && state.fulltextHits) {
          return state.fulltextHits.has(doc.id);
        }
        for (const t of terms) {
          if (!doc._searchBlob.includes(t)) return false;
        }
      }
      return true;
    });

    result.sort((a, b) => {
      switch (state.sortBy) {
        case "articles_desc":
          return (Number(b.article_count) || 0) - (Number(a.article_count) || 0);
        case "title_asc":
          return faCollator.compare(a.title || "", b.title || "");
        case "type_asc":
          return faCollator.compare(a.type || "", b.type || "") || faCollator.compare(a.title || "", b.title || "");
        case "approved_desc":
        default: {
          const da = a.approved_at || "";
          const db = b.approved_at || "";
          return db > da ? 1 : db < da ? -1 : 0;
        }
      }
    });

    state.filtered = result;
    const maxPage = Math.max(1, Math.ceil(result.length / PAGE_SIZE));
    if (state.page > maxPage) state.page = maxPage;

    renderActiveChips();
    renderResults();
  }

  function renderActiveChips() {
    const chips = [];
    if (state.selectedType) {
      chips.push({ key: "type", label: `نوع سند: ${state.selectedType}` });
    }
    if (state.selectedSubtype) {
      chips.push({ key: "subtype", label: `زیرنوع: ${state.selectedSubtype}` });
    }
    if (state.selectedTopic) {
      chips.push({ key: "topic", label: `موضوع: ${state.selectedTopic}` });
    }
    if (state.selectedAuthority) {
      chips.push({ key: "auth", label: `مرجع: ${state.selectedAuthority}` });
    }
    if (state.query.trim()) {
      chips.push({ key: "query", label: `جستجو: «${state.query.trim()}»` });
    }

    const wrap = el("activeFilterChips");
    wrap.innerHTML = chips
      .map(
        (c) =>
          `<button type="button" class="filter-chip" data-chip="${c.key}">${escapeHtml(c.label)} <span>×</span></button>`
      )
      .join("");

    wrap.querySelectorAll(".filter-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.getAttribute("data-chip");
        if (k === "type") state.selectedType = "";
        if (k === "subtype") {
          state.selectedSubtype = "";
          el("subtypeSelect").value = "";
        }
        if (k === "topic") state.selectedTopic = "";
        if (k === "auth") {
          state.selectedAuthority = "";
          el("authoritySelect").value = "";
        }
        if (k === "query") {
          state.query = "";
          state.fulltextHits = null;
          el("searchInput").value = "";
          el("clearSearchBtn").classList.add("hidden");
        }
        state.page = 1;
        renderTypeStrip();
        renderTopicsSidebar();
        applyFilters();
      });
    });
  }

  // ------------------------------------------------------------------
  // Results Rendering (Cards & Table)
  // ------------------------------------------------------------------
  function renderResults() {
    const total = state.filtered.length;
    el("resultsCountText").textContent = `نمایش ${fmtNum(total)} از ${fmtNum(state.docs.length)} سند کرال‌شده`;

    const container = el("documentsContainer");
    const emptyEl = el("emptyState");
    const pagBar = el("paginationBar");

    if (!total) {
      container.innerHTML = "";
      emptyEl.classList.remove("hidden");
      pagBar.classList.add("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    const start = (state.page - 1) * PAGE_SIZE;
    const slice = state.filtered.slice(start, start + PAGE_SIZE);

    if (state.viewMode === "table") {
      container.className = "docs-table-wrap";
      container.innerHTML = renderTableView(slice);
    } else {
      container.className = "docs-cards";
      container.innerHTML = slice.map(renderCardItem).join("");
    }

    // Bind open-document clicks & topic tag clicks
    container.querySelectorAll("[data-open-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-open-id");
        const doc = state.docs.find((d) => d.id === id);
        if (doc) openReader(doc);
      });
    });

    container.querySelectorAll("[data-filter-topic]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedTopic = btn.getAttribute("data-filter-topic") || "";
        state.page = 1;
        renderTopicsSidebar();
        applyFilters();
      });
    });

    const totalPages = Math.ceil(total / PAGE_SIZE);
    if (totalPages > 1) {
      pagBar.classList.remove("hidden");
      el("pageInfoText").textContent = `صفحه ${fmtNum(state.page)} از ${fmtNum(totalPages)}`;
      el("prevPageBtn").disabled = state.page <= 1;
      el("nextPageBtn").disabled = state.page >= totalPages;
    } else {
      pagBar.classList.add("hidden");
    }
  }

  function renderCardItem(doc) {
    const meta = typeMeta(doc.type);
    const hits = state.fulltextHits ? state.fulltextHits.get(doc.id) : null;

    const hitsHtml =
      hits && hits.length
        ? `<div class="hit-snippets">
            ${hits
              .map(
                (h) => `
              <div class="hit-snippet">
                <strong>${escapeHtml(h.label || "بند")}:</strong>
                <span>${highlightText(h.snippet, state.query)}</span>
              </div>`
              )
              .join("")}
          </div>`
        : doc.excerpt
        ? `<p class="doc-excerpt">${highlightText(doc.excerpt, state.query)}</p>`
        : "";

    const topicsHtml = doc._topics.length
      ? `<div class="doc-topics">
          ${doc._topics
            .map(
              (t) =>
                `<button type="button" class="topic-tag" data-filter-topic="${escapeHtml(t)}"># ${escapeHtml(
                  t
                )}</button>`
            )
            .join("")}
        </div>`
      : "";

    return `
      <article class="doc-card">
        <div class="doc-card-top">
          <div class="doc-badges">
            <span class="type-badge ${meta.cls}">${escapeHtml(doc.type || "سند")}</span>
            ${
              doc.document_subtype && doc.document_subtype !== doc.type
                ? `<span class="meta-pill">${escapeHtml(doc.document_subtype)}</span>`
                : ""
            }
            ${doc.status ? `<span class="meta-pill">${toFaDigits(escapeHtml(doc.status))}</span>` : ""}
          </div>
          <span class="meta-pill">${fmtNum(doc.article_count || 0)} ماده / بند</span>
        </div>

        <button type="button" class="doc-title-btn" data-open-id="${escapeHtml(doc.id)}">
          ${highlightText(doc.title || doc.id, state.query)}
        </button>

        ${hitsHtml}
        ${topicsHtml}

        <div class="doc-card-foot">
          <div class="doc-meta-inline">
            ${doc.approval_authority ? `<span>مرجع: ${escapeHtml(doc.approval_authority)}</span>` : ""}
            ${doc.approved_at ? `<span>تصویب: ${toFaDigits(escapeHtml(doc.approved_at))}</span>` : ""}
            <span>شناسه: <code>${escapeHtml(String(doc.id).slice(0, 22))}</code></span>
          </div>
          <div class="doc-actions">
            <button type="button" class="btn btn-primary btn-sm" data-open-id="${escapeHtml(doc.id)}">
              مشاهده متن و جزئیات
            </button>
            <a href="${escapeHtml(doc.url)}" target="_blank" rel="noopener noreferrer" class="btn btn-ghost btn-sm">
              داتا ↗
            </a>
          </div>
        </div>
      </article>
    `;
  }

  function renderTableView(slice) {
    return `
      <table class="docs-table">
        <thead>
          <tr>
            <th>عنوان سند</th>
            <th>نوع سند</th>
            <th>موضوعات</th>
            <th>مرجع تصویب</th>
            <th>تاریخ تصویب</th>
            <th>تعداد مواد</th>
            <th>عملیات</th>
          </tr>
        </thead>
        <tbody>
          ${slice
            .map((doc) => {
              const meta = typeMeta(doc.type);
              return `
                <tr>
                  <td>
                    <button type="button" class="doc-title-btn" style="font-size:0.88rem;margin:0" data-open-id="${escapeHtml(doc.id)}">
                      ${highlightText(doc.title || doc.id, state.query)}
                    </button>
                  </td>
                  <td><span class="type-badge ${meta.cls}">${escapeHtml(doc.type || "—")}</span></td>
                  <td>${escapeHtml(doc._topics.slice(0, 3).join("، ") || "—")}</td>
                  <td>${escapeHtml(doc.approval_authority || "—")}</td>
                  <td>${doc.approved_at ? toFaDigits(escapeHtml(doc.approved_at)) : "—"}</td>
                  <td>${fmtNum(doc.article_count || 0)}</td>
                  <td>
                    <button type="button" class="btn btn-ghost btn-sm" data-open-id="${escapeHtml(doc.id)}">مطالعه</button>
                  </td>
                </tr>
              `;
            })
            .join("")}
        </tbody>
      </table>
    `;
  }

  // ------------------------------------------------------------------
  // Slide-Over Full Document Reader
  // ------------------------------------------------------------------
  function scanLink(text, primary = false) {
    const match = /مشاهده تصویر سند:\s*(https?:\/\/[^\s<>"']+)/u.exec(text || "");
    if (!match) return "";
    return `<a href="${escapeHtml(match[1])}" target="_blank" rel="noopener noreferrer" class="btn ${primary ? "btn-primary" : "btn-ghost"} btn-sm">مشاهده تصویر سند ↗</a>`;
  }

  async function fetchReaderPayload(doc, signal) {
    let payload;
    if (doc.viewer_pack) {
      const res = await fetch(`./data/viewer/${encodeURIComponent(doc.viewer_pack)}.bin`, { signal, cache: "no-cache" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const stream = res.body.pipeThrough(new DecompressionStream("gzip"));
      const pack = await new Response(stream).json();
      payload = pack[doc.id];
    } else {
      const res = await fetch(`./data/docs/${encodeURIComponent(doc.safe_id)}.json`, { signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      payload = await res.json();
    }
    if (!payload || payload.id !== doc.id || !Array.isArray(payload.articles)) {
      throw new Error("Invalid document payload");
    }
    return payload;
  }

  async function openReader(doc) {
    state.readerRequest?.abort();
    const request = new AbortController();
    state.readerRequest = request;
    state.activeDoc = doc;
    state.activeDocPayload = null;
    updateDocCsvButton(true);
    state.readerQuery = state.searchMode === "fulltext" ? state.query.trim() : "";
    state.readerShownCount = ARTICLE_BATCH;

    el("articleSearchInput").value = state.readerQuery;
    el("readerBackdrop").classList.remove("hidden");
    el("readerBackdrop").setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";

    const meta = typeMeta(doc.type);
    el("readerBadges").innerHTML = `
      <span class="type-badge ${meta.cls}">${escapeHtml(doc.type || "سند")}</span>
      ${doc.subject ? `<span class="meta-pill">موضوع: ${escapeHtml(doc.subject)}</span>` : ""}
      ${doc.status ? `<span class="meta-pill">${toFaDigits(escapeHtml(doc.status))}</span>` : ""}
    `;
    el("readerTitle").textContent = doc.title || doc.id;
    const sourceUrl = doc.url || `https://datta.ir/library/${encodeURIComponent(doc.id)}`;
    el("readerDattaLink").href = sourceUrl;

    renderReaderMeta(doc);
    populateReaderJump([]);
    el("articleFilterStat").textContent = "";

    const body = el("readerBody");
    body.innerHTML = `
      <div class="state-box">
        <div class="spinner"></div>
        <p>در حال بارگذاری متن کامل مواد سند...</p>
      </div>
    `;

    try {
      if (doc.has_local_doc === false && !doc.viewer_pack) throw new Error("Unpublished document");
      const payload = await fetchReaderPayload(doc, request.signal);
      if (request.signal.aborted) return;
      state.activeDocPayload = payload;
      renderReaderMeta({ ...doc, ...payload });
      populateReaderJump(payload.articles || []);
      renderReaderArticles();
    } catch {
      if (request.signal.aborted) return;
      const unpublished = doc.has_local_doc === false && !doc.viewer_pack;
      const scan = scanLink(doc.excerpt, true);
      const sourceHasNoText = scan && /متن .* هنوز وارد سامانه نشده است/.test(doc.excerpt || "");
      const heading = sourceHasNoText
        ? "متن تایپی در منبع موجود نیست"
        : unpublished ? "متن کامل در نمایشگر منتشر نشده است" : "خطا در بارگذاری متن کامل";
      const message = sourceHasNoText
        ? "طبق دادهٔ کرال‌شده، منبع به‌جای متن تایپی به تصویر سند ارجاع می‌دهد."
        : unpublished ? "متن این سند روی این نمایشگر در دسترس نیست." : "بارگذاری متن ناموفق بود؛ دوباره تلاش کنید.";
      body.innerHTML = `
        <div class="state-box">
          <h3>${heading}</h3>
          <p>${message}</p>
          ${!sourceHasNoText && doc.excerpt ? `<blockquote class="article-block" style="text-align:right">${escapeHtml(doc.excerpt)}</blockquote>` : ""}
          ${scan || `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-ghost btn-sm">
            صفحه سند در داتا ↗
          </a>`}
        </div>
      `;
    } finally {
      if (!request.signal.aborted) updateDocCsvButton();
    }
  }

  function renderReaderMeta(doc) {
    const topics = getDocTopics(doc);
    const items = [
      ["شناسه سند", doc.id],
      ["نوع سند", doc.type || "—"],
      ["موضوعات", topics.join("، ") || "—"],
      ["مرجع تصویب", doc.approval_authority || "—"],
      ["تاریخ تصویب", doc.approved_at ? toFaDigits(doc.approved_at) : "—"],
      ["تعداد مواد", fmtNum(doc.article_count || (doc.articles ? doc.articles.length : 0))],
    ];
    if (doc.source_url) {
      items.push(["منبع اصلی", `<a href="${escapeHtml(doc.source_url)}" target="_blank" rel="noopener" style="color:var(--accent)">لینک مرجع ↗</a>`]);
    }
    el("readerMetaGrid").innerHTML = items
      .map(
        ([k, v]) =>
          `<div class="reader-meta-item"><span>${escapeHtml(k)}:</span><strong>${
            String(v).startsWith("<a ") ? v : escapeHtml(v)
          }</strong></div>`
      )
      .join("");
  }

  function populateReaderJump(articles) {
    const sel = el("articleJumpSelect");
    if (!articles.length) {
      sel.innerHTML = `<option value="">بدون فهرست مواد</option>`;
      return;
    }
    sel.innerHTML =
      `<option value="">پرش سریع به ماده / بخش (${fmtNum(articles.length)})...</option>` +
      articles
        .slice(0, 400)
        .map((a, idx) => {
          const title = a.toc_label || a.label || `بند ${idx + 1}`;
          return `<option value="${idx}">${escapeHtml(toFaDigits(title.slice(0, 60)))}</option>`;
        })
        .join("");
  }

  function renderReaderArticles() {
    const payload = state.activeDocPayload;
    if (!payload) return;

    const allArticles = payload.articles || [];
    if (!allArticles.length) {
      el("articleFilterStat").textContent = "";
      el("readerBody").innerHTML = `<div class="state-box"><p>در نسخهٔ کرال‌شده هیچ ماده یا بخشی ثبت نشده است.</p></div>`;
      return;
    }
    const qNorm = normFa(state.readerQuery);
    const terms = qNorm ? qNorm.split(" ").filter(Boolean) : [];

    const filtered = terms.length
      ? allArticles.filter((a) => {
          const blob = normFa(`${a.label || ""} ${a.toc_label || ""} ${a.text || ""}`);
          return terms.every((t) => blob.includes(t));
        })
      : allArticles;

    el("articleFilterStat").textContent = terms.length
      ? `${fmtNum(filtered.length)} از ${fmtNum(allArticles.length)} ماده منطبق`
      : `${fmtNum(allArticles.length)} ماده / بند`;

    const body = el("readerBody");
    if (!filtered.length) {
      body.innerHTML = `<div class="state-box"><p>ماده‌ای با عبارت «${escapeHtml(state.readerQuery)}» در این سند یافت نشد.</p></div>`;
      return;
    }

    const visible = filtered.slice(0, state.readerShownCount);
    const blocks = visible.map(
      (a, idx) => `
      <section class="article-block" id="reader-art-${idx}">
        <div class="article-block-head">
          <div>
            <span class="article-label">${highlightText(toFaDigits(a.label || `بند ${idx + 1}`), state.readerQuery)}</span>
            ${a.toc_label ? `<span class="article-toc">(${escapeHtml(a.toc_label)})</span>` : ""}
          </div>
          <div class="doc-badges">
            ${(a.topics || [])
              .slice(0, 3)
              .map((t) => `<span class="meta-pill"># ${escapeHtml(t)}</span>`)
              .join("")}
            <button type="button" class="btn btn-ghost btn-sm" data-copy-art="${idx}">کپی متن</button>
          </div>
        </div>
        <p class="article-text">${highlightText(a.text || "", state.readerQuery)}</p>
        ${scanLink(a.text)}
      </section>
    `
    );

    if (filtered.length > visible.length) {
      blocks.push(`
        <button id="loadMoreArticlesBtn" type="button" class="btn btn-ghost" style="align-self:center;padding:10px 22px">
          نمایش مواد بیشتر (${fmtNum(filtered.length - visible.length)} ماده باقی‌مانده)
        </button>
      `);
    }

    body.innerHTML = blocks.join("");

    body.querySelectorAll("[data-copy-art]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-copy-art"));
        const art = visible[idx];
        if (art) {
          navigator.clipboard.writeText(`${art.label || ""}\n${art.text || ""}`);
          const prev = btn.textContent;
          btn.textContent = "کپی شد ✓";
          setTimeout(() => (btn.textContent = prev), 1400);
        }
      });
    });

    const moreBtn = el("loadMoreArticlesBtn");
    if (moreBtn) {
      moreBtn.addEventListener("click", () => {
        state.readerShownCount += ARTICLE_BATCH;
        renderReaderArticles();
      });
    }
  }

  function closeReader() {
    state.readerRequest?.abort();
    state.readerRequest = null;
    el("readerBackdrop").classList.add("hidden");
    el("readerBackdrop").setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
    state.activeDoc = null;
    state.activeDocPayload = null;
    updateDocCsvButton();
  }

  // ------------------------------------------------------------------
  // Export (JSON / CSV)
  // ------------------------------------------------------------------
  function downloadBlob(content, filename, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function updateDocCsvButton(loading = false) {
    const btn = el("exportDocCsvBtn");
    const hasArticles = state.activeDocPayload?.articles.length > 0;
    btn.disabled = loading || !state.activeDoc;
    btn.textContent = loading || !state.activeDoc ? "دانلود CSV سند"
      : hasArticles ? "دانلود CSV مواد" : "دانلود CSV فراداده";
    btn.title = loading ? "در انتظار بارگذاری متن سند"
      : hasArticles ? "دانلود همهٔ مواد، بدون محدودیت جستجو یا تعداد نمایش"
        : "متن مواد در دسترس نیست؛ فقط مشخصات و گزیده (در صورت وجود) دانلود می‌شوند";
  }

  function csvCell(value) {
    const text = String(value ?? "");
    // Quoting alone does not stop spreadsheet apps from executing formulas.
    const safe = /^[\t\r\n]|^\s*[=+@-]/u.test(text) ? `'${text}` : text;
    return `"${safe.replace(/"/g, '""')}"`;
  }

  function exportDocCsv() {
    if (!state.activeDoc || el("exportDocCsvBtn").disabled) return;
    const payload = state.activeDocPayload;
    const doc = { ...state.activeDoc, ...payload };
    const articles = payload?.articles || [];
    const metadata = ["id", "title", "type", "subject", "approval_authority", "approved_at", "status", "article_count", "url", "source_url"];
    const values = metadata.map((key) => doc[key]);
    const rows = articles.length
      ? [
          [...metadata, "article_number", "article_id", "article_label", "toc_label", "article_text"],
          ...articles.map((a, i) => [...values, i + 1, a.id, a.label, a.toc_label, a.text]),
        ]
      : [[...metadata, "excerpt"], [...values, doc.excerpt]];
    const suffix = articles.length ? "articles" : "metadata";
    const safeId = String(doc.id).replace(/[^a-z0-9_-]/gi, "_");
    const csv = "\uFEFF" + rows.map((row) => row.map(csvCell).join(",")).join("\r\n") + "\r\n";
    downloadBlob(csv, `datta-${safeId}-${suffix}.csv`, "text/csv;charset=utf-8");
  }

  function exportFilteredJson() {
    const clean = state.filtered.map(({ _topics, _searchBlob, ...rest }) => rest);
    downloadBlob(JSON.stringify(clean, null, 2), `datta-export-${clean.length}.json`, "application/json;charset=utf-8");
  }

  function exportFilteredCsv() {
    const cols = ["id", "title", "type", "subject", "approval_authority", "approved_at", "status", "article_count", "url"];
    const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const lines = [
      cols.join(","),
      ...state.filtered.map((d) => cols.map((c) => esc(d[c])).join(",")),
    ];
    // Add UTF-8 BOM so Excel opens Persian text cleanly
    downloadBlob("\uFEFF" + lines.join("\n"), `datta-export-${state.filtered.length}.csv`, "text/csv;charset=utf-8");
  }

  // ------------------------------------------------------------------
  // Event Listeners
  // ------------------------------------------------------------------
  function bindEvents() {
    const searchInput = el("searchInput");
    const clearBtn = el("clearSearchBtn");

    searchInput.addEventListener("input", () => {
      state.query = searchInput.value;
      state.page = 1;
      clearBtn.classList.toggle("hidden", !state.query);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(triggerSearchAndFilter, state.searchMode === "fulltext" ? 240 : 60);
    });

    clearBtn.addEventListener("click", () => {
      state.query = "";
      state.fulltextHits = null;
      searchInput.value = "";
      clearBtn.classList.add("hidden");
      state.page = 1;
      applyFilters();
    });

    el("searchModeBar").querySelectorAll(".mode-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.getAttribute("data-mode") || "meta";
        state.searchMode = mode;
        el("searchModeBar").querySelectorAll(".mode-pill").forEach((b) => b.classList.toggle("active", b === btn));
        el("searchModeHint").textContent =
          mode === "fulltext"
            ? state.serverFullTextAvailable
              ? "جستجوی عمیق در متن تک‌تک مواد، تبصره‌ها و آرای ذخیره شده"
              : "در حالت میزبانی استاتیک، جستجو روی عنوان، گزیده و موضوعات انجام می‌شود"
            : "جستجوی آنی در عنوان، خلاصه، نوع سند، موضوعات و مرجع تصویب";
        state.page = 1;
        triggerSearchAndFilter();
      });
    });

    el("topicSearchInput").addEventListener("input", (e) => {
      state.topicFilterQuery = e.target.value;
      renderTopicsSidebar();
    });

    el("subtypeSelect").addEventListener("change", (e) => {
      state.selectedSubtype = e.target.value;
      state.page = 1;
      applyFilters();
    });

    el("authoritySelect").addEventListener("change", (e) => {
      state.selectedAuthority = e.target.value;
      state.page = 1;
      applyFilters();
    });

    el("onlyFullTextCheck").addEventListener("change", (e) => {
      state.onlyFullText = e.target.checked;
      state.page = 1;
      applyFilters();
    });

    const resetAll = () => {
      state.selectedType = "";
      state.selectedSubtype = "";
      state.selectedTopic = "";
      state.selectedAuthority = "";
      state.onlyFullText = false;
      state.query = "";
      state.topicFilterQuery = "";
      state.fulltextHits = null;
      state.page = 1;
      el("searchInput").value = "";
      el("clearSearchBtn").classList.add("hidden");
      el("topicSearchInput").value = "";
      el("subtypeSelect").value = "";
      el("authoritySelect").value = "";
      el("onlyFullTextCheck").checked = false;
      renderTypeStrip();
      renderTopicsSidebar();
      applyFilters();
    };

    el("resetFiltersBtn").addEventListener("click", resetAll);
    el("emptyResetBtn").addEventListener("click", resetAll);

    el("sortSelect").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      state.page = 1;
      applyFilters();
    });

    document.querySelectorAll(".view-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.viewMode = btn.getAttribute("data-view") || "cards";
        document.querySelectorAll(".view-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderResults();
      });
    });

    el("prevPageBtn").addEventListener("click", () => {
      if (state.page > 1) {
        state.page -= 1;
        renderResults();
        window.scrollTo({ top: 260, behavior: "smooth" });
      }
    });

    el("nextPageBtn").addEventListener("click", () => {
      const maxPage = Math.ceil(state.filtered.length / PAGE_SIZE);
      if (state.page < maxPage) {
        state.page += 1;
        renderResults();
        window.scrollTo({ top: 260, behavior: "smooth" });
      }
    });

    // Reader events
    el("closeReaderBtn").addEventListener("click", closeReader);
    el("readerBackdrop").addEventListener("click", (e) => {
      if (e.target === el("readerBackdrop")) closeReader();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && state.activeDoc) closeReader();
    });

    el("articleSearchInput").addEventListener("input", (e) => {
      state.readerQuery = e.target.value;
      state.readerShownCount = ARTICLE_BATCH;
      renderReaderArticles();
    });

    el("articleJumpSelect").addEventListener("change", (e) => {
      const idx = Number(e.target.value);
      if (!Number.isNaN(idx) && e.target.value !== "") {
        if (idx >= state.readerShownCount) {
          state.readerShownCount = idx + ARTICLE_BATCH;
          renderReaderArticles();
        }
        const target = document.getElementById(`reader-art-${idx}`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });

    el("exportDocCsvBtn").addEventListener("click", exportDocCsv);

    el("copyDocJsonBtn").addEventListener("click", () => {
      const data = state.activeDocPayload || state.activeDoc;
      if (data) {
        navigator.clipboard.writeText(JSON.stringify(data, null, 2));
        const btn = el("copyDocJsonBtn");
        const prev = btn.textContent;
        btn.textContent = "کپی شد ✓";
        setTimeout(() => (btn.textContent = prev), 1400);
      }
    });

    el("exportJsonBtn").addEventListener("click", exportFilteredJson);
    el("exportCsvBtn").addEventListener("click", exportFilteredCsv);
  }

  // Boot
  initTheme();
  bindEvents();
  loadData();
})();
