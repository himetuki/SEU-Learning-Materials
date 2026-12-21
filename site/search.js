/**
 * Pages 课程搜索：沿用精确子串匹配，并叠加可配置的等价别名与近似课程召回。
 * 别名/近似关系及权重、阈值均来自 data.json 的 search 配置。
 */
const LEADING_TAG_PATTERN = /^\s*【[^】]*】\s*/u;
const TRAILING_PAREN_PATTERN = /\s*[\(（][^()（）]*[\)）]\s*$/u;

function normalizeToken(value, normalization) {
  let text = String(value ?? "");
  if (normalization.unicodeNFKC) text = text.normalize("NFKC");
  if (normalization.caseFold) text = text.toLowerCase();
  if (normalization.removeWhitespace) text = text.replace(/\s+/gu, "");
  return text;
}

function expandNameVariants(value, normalization, normalize) {
  const variants = new Set();
  const queue = [String(value ?? "")];
  const seen = new Set();
  while (queue.length) {
    const current = queue.shift();
    if (seen.has(current)) continue;
    seen.add(current);
    const normalized = normalize(current);
    if (normalized) variants.add(normalized);
    if (normalization.stripLeadingBracketTag) {
      const stripped = current.replace(LEADING_TAG_PATTERN, "");
      if (stripped !== current && !seen.has(stripped)) queue.push(stripped);
    }
    if (normalization.stripTrailingParenthetical) {
      const stripped = current.replace(TRAILING_PAREN_PATTERN, "");
      if (stripped !== current && !seen.has(stripped)) queue.push(stripped);
    }
  }
  return variants;
}

function buildEquivalenceIndex(groups, normalization, normalize) {
  const equivalences = [];
  const termToGroupIds = new Map();
  for (const [index, group] of groups.entries()) {
    const id = group.id || `equivalence-${index}`;
    const terms = new Set();
    for (const term of group.terms || []) {
      for (const variant of expandNameVariants(term, normalization, normalize)) {
        terms.add(variant);
      }
    }
    const groupIndex = equivalences.length;
    equivalences.push({ id, terms });
    for (const term of terms) {
      const ids = termToGroupIds.get(term) || [];
      ids.push(groupIndex);
      termToGroupIds.set(term, ids);
    }
  }
  return { equivalences, termToGroupIds };
}

function buildNearGroups(groups, normalization, normalize, equivalences, termToGroupIds) {
  return (groups || []).map((group, index) => {
    const terms = new Set();
    for (const label of group.terms || []) {
      for (const variant of expandNameVariants(label, normalization, normalize)) {
        terms.add(variant);
        for (const groupId of termToGroupIds.get(variant) || []) {
          for (const term of equivalences[groupId].terms) terms.add(term);
        }
      }
    }
    return { id: group.id || `approximation-${index}`, terms };
  });
}

function buildCourseMeta(course, normalization, normalize, equivalences, termToGroupIds) {
  const variants = expandNameVariants(course.name, normalization, normalize);
  const equivalenceIds = new Set();
  for (const variant of variants) {
    for (const groupId of termToGroupIds.get(variant) || []) {
      equivalenceIds.add(groupId);
    }
  }
  const identityTerms = new Set(variants);
  for (const groupId of equivalenceIds) {
    for (const term of equivalences[groupId].terms) identityTerms.add(term);
  }
  const haystack = [course.name, course.college, course.path, ...(course.subdirs || [])]
    .join(" ")
    .toLowerCase();
  return { variants, equivalenceIds, identityTerms, haystack };
}

function queryMatchesTerms(queryVariants, terms, minQueryLength) {
  for (const queryVariant of queryVariants) {
    if (!queryVariant || queryVariant.length < minQueryLength) continue;
    for (const term of terms) {
      if (term === queryVariant || term.includes(queryVariant)) return true;
    }
  }
  return false;
}

function buildQueryContext(query, config, normalization, normalize, equivalences, nearGroups) {
  const trimmed = String(query ?? "").trim();
  if (!trimmed) return null;
  const rawLower = trimmed.toLowerCase();
  const variants = expandNameVariants(trimmed, normalization, normalize);
  const thresholds = config.thresholds || {};
  const aliasMinLength = Number(thresholds.aliasMinQueryLength ?? 0);
  const nearMinLength = Number(thresholds.nearMinQueryLength ?? 0);
  const aliasGroupIds = new Set();
  equivalences.forEach((group, index) => {
    if (queryMatchesTerms(variants, group.terms, aliasMinLength)) aliasGroupIds.add(index);
  });
  const nearGroupIds = new Set();
  nearGroups.forEach((group, index) => {
    if (queryMatchesTerms(variants, group.terms, nearMinLength)) nearGroupIds.add(index);
  });
  return { rawLower, variants, aliasGroupIds, nearGroupIds };
}

function matchTier(meta, queryContext, nearGroups) {
  if (meta.haystack.includes(queryContext.rawLower)) return "exact";
  for (const groupId of meta.equivalenceIds) {
    if (queryContext.aliasGroupIds.has(groupId)) return "alias";
  }
  for (const nearGroupId of queryContext.nearGroupIds) {
    const terms = nearGroups[nearGroupId].terms;
    for (const identity of meta.identityTerms) {
      if (terms.has(identity)) return "near";
    }
  }
  return null;
}

function compareBySelectedSort(a, b, sort, order) {
  if (sort === "category") {
    return (order.get(a.college) ?? 999) - (order.get(b.college) ?? 999)
      || a.name.localeCompare(b.name, "zh-CN");
  }
  if (sort === "updated") {
    return (b.last_update || "").localeCompare(a.last_update || "")
      || a.name.localeCompare(b.name, "zh-CN");
  }
  if (sort === "files") {
    return b.files - a.files || a.name.localeCompare(b.name, "zh-CN");
  }
  return 0;
}

export function buildSearchIndex(data) {
  const config = data.search || {};
  const normalization = config.normalization || {};
  const normalize = (value) => normalizeToken(value, normalization);
  const { equivalences, termToGroupIds } = buildEquivalenceIndex(
    config.equivalences || [],
    normalization,
    normalize,
  );
  const nearGroups = buildNearGroups(
    config.approximations || [],
    normalization,
    normalize,
    equivalences,
    termToGroupIds,
  );
  const weights = {};
  for (const [tier, value] of Object.entries(config.ranking?.weights || {})) {
    weights[tier] = Number(value);
  }
  const courseMeta = new Map();
  for (const course of data.courses || []) {
    courseMeta.set(
      course,
      buildCourseMeta(course, normalization, normalize, equivalences, termToGroupIds),
    );
  }
  return { config, normalization, normalize, equivalences, nearGroups, weights, courseMeta };
}

function tierWeight(index, tier) {
  const weight = index.weights[tier];
  return Number.isFinite(weight) ? weight : 0;
}

export function searchCourses(index, courses, { category = "全部", query = "", sort = "category", order = new Map() } = {}) {
  const queryContext = buildQueryContext(
    query,
    index.config,
    index.normalization,
    index.normalize,
    index.equivalences,
    index.nearGroups,
  );
  const rows = [];
  for (const course of courses) {
    if (category !== "全部" && course.college !== category) continue;
    if (!queryContext) {
      rows.push({ course, tier: null });
      continue;
    }
    const meta = index.courseMeta.get(course);
    const tier = meta ? matchTier(meta, queryContext, index.nearGroups) : null;
    if (tier) rows.push({ course, tier });
  }
  rows.sort((a, b) => {
    if (queryContext) {
      const weightDiff = tierWeight(index, b.tier) - tierWeight(index, a.tier);
      if (weightDiff) return weightDiff;
    }
    return compareBySelectedSort(a.course, b.course, sort, order);
  });
  if (!queryContext) return rows.map((row) => row.course);
  return rows.map((row) => ({ ...row.course, matchTier: row.tier }));
}
