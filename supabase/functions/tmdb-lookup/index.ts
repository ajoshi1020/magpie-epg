// Supabase Edge Function: tmdb-lookup
// Cache-first TMDB metadata proxy for Magpie TV / macOS / iOS.
//
// Secrets required (set via `supabase secrets set`):
//   TMDB_API_KEY              - your TMDB v3 API key (never shipped in APKs!)
//   SUPABASE_URL              - auto-provided by Supabase runtime
//   SUPABASE_SERVICE_ROLE_KEY - auto-provided by Supabase runtime (or set custom SECRET_KEY)

const TMDB_BASE = "https://api.themoviedb.org/3";

const CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
};

const ADVISORY_MAP: Array<[string[], string]> = [
  [["gore", "graphic violence", "splatter", "torture", "decapitation", "brutality"], "Gore / Graphic Violence"],
  [["violence", "fight", "murder", "shootout", "assassin", "gunfight", "martial arts", "massacre", "war", "battle"], "Violence"],
  [["profanity", "strong language", "foul language", "curse"], "Language"],
  [["nudity", "sex", "erotic", "sexual", "sensual", "affair"], "Sexual Content / Nudity"],
  [["drug", "cocaine", "heroin", "marijuana", "substance", "addiction", "cartel"], "Substance Use"],
  [["alcohol", "drinking", "drunk", "bar fight"], "Alcohol"],
  [["horror", "demon", "ghost", "haunted", "slasher", "zombie", "monster", "supernatural", "occult"], "Frightening Scenes"],
  [["self harm", "suicide", "depression", "mental illness"], "Mature Themes"],
  [["smoking", "cigarette", "tobacco"], "Smoking"],
];

function normTitle(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function cleanSearchTitle(raw: string): string {
  return raw
    .replace(/\s*\([^)]*\)\s*$/g, "")
    .replace(/\b(4k|uhd|fhd|hd|hdr|1080p|720p|2160p|hindi|english|dubbed|subbed)\b/gi, "")
    .replace(/\s+/g, " ")
    .trim();
}

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...CORS_HEADERS, "Content-Type": "application/json" },
  });
}

function extractCert(d: any, isSeries: boolean): string {
  const order = ["US", "IN", "GB", "CA"];
  if (!isSeries) {
    const results = d?.release_dates?.results ?? [];
    for (const country of order) {
      const entry = results.find((r: any) => r?.iso_3166_1 === country);
      for (const rel of entry?.release_dates ?? []) {
        const c = String(rel?.certification ?? "").trim();
        if (c) return c;
      }
    }
  } else {
    const results = d?.content_ratings?.results ?? [];
    for (const country of order) {
      const entry = results.find((r: any) => r?.iso_3166_1 === country);
      const c = String(entry?.rating ?? "").trim();
      if (c) return c;
    }
  }
  return "";
}

function extractTrailer(d: any): string {
  const vids = d?.videos?.results ?? [];
  let best = "";
  for (const v of vids) {
    if (v?.site !== "YouTube") continue;
    const key = String(v?.key ?? "").trim();
    if (!key) continue;
    if (v?.type === "Trailer" && v?.official) return key;
    if (v?.type === "Trailer" && !best) best = key;
    else if (!best) best = key;
  }
  return best;
}

function extractAdvisories(d: any): string[] {
  const kwBlock = d?.keywords ?? {};
  const kwList = kwBlock.keywords ?? kwBlock.results ?? [];
  const blob = kwList.map((k: any) => String(k?.name ?? "").toLowerCase()).join(" ");
  const tags: string[] = [];
  for (const [needles, label] of ADVISORY_MAP) {
    if (needles.some((n) => blob.includes(n))) tags.push(label);
    if (tags.length >= 4) break;
  }
  return tags;
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") {
    return new Response("ok", { headers: CORS_HEADERS });
  }

  try {
    let rawTitle = "";
    let year = 0;
    let isSeries = false;

    if (req.method === "GET") {
      const url = new URL(req.url);
      rawTitle = (url.searchParams.get("title") ?? "").trim();
      year = parseInt(url.searchParams.get("year") ?? "0", 10) || 0;
      isSeries = url.searchParams.get("is_series") === "true";
    } else {
      const body = await req.json().catch(() => ({}));
      rawTitle = String(body?.title ?? "").trim();
      year = parseInt(String(body?.year ?? "0"), 10) || 0;
      isSeries = Boolean(body?.is_series);
    }

    if (!rawTitle) {
      return jsonResp({ error: "Missing title" }, 400);
    }

    const cleanTitle = cleanSearchTitle(rawTitle) || rawTitle;
    const norm = normTitle(cleanTitle);
    if (!norm) {
      return jsonResp({ error: "Invalid title" }, 400);
    }
    const key = `${norm}:${year}`;

    const supabaseUrl = Deno.env.get("SUPABASE_URL") ?? "";
    const serviceKey =
      Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ??
      Deno.env.get("SERVICE_KEY") ??
      "";
    const tmdbKey = Deno.env.get("TMDB_API_KEY") ?? "";

    const restHeaders = {
      apikey: serviceKey,
      Authorization: `Bearer ${serviceKey}`,
      "Content-Type": "application/json",
    };

    // 1. Check Supabase cache first (exact key, then fallback prefix if year unknown)
    if (supabaseUrl && serviceKey) {
      const exactUrl = `${supabaseUrl}/rest/v1/magpie_titles?key=eq.${encodeURIComponent(key)}&select=key,tmdb_meta,rating_reason&limit=1`;
      const cacheRes = await fetch(exactUrl, { headers: restHeaders });
      if (cacheRes.ok) {
        const rows = await cacheRes.json();
        const row = rows?.[0];
        if (row?.tmdb_meta) {
          return jsonResp({
            cached: true,
            key: row.key,
            tmdb_meta: row.tmdb_meta,
            rating_reason: row.rating_reason ?? "",
          });
        }
      }
      if (year === 0) {
        const prefixUrl = `${supabaseUrl}/rest/v1/magpie_titles?key=like.${encodeURIComponent(norm + ":%")}&tmdb_meta=not.is.null&select=key,tmdb_meta,rating_reason&limit=1`;
        const pRes = await fetch(prefixUrl, { headers: restHeaders });
        if (pRes.ok) {
          const rows = await pRes.json();
          const row = rows?.[0];
          if (row?.tmdb_meta) {
            return jsonResp({
              cached: true,
              key: row.key,
              tmdb_meta: row.tmdb_meta,
              rating_reason: row.rating_reason ?? "",
            });
          }
        }
      }
    }

    if (!tmdbKey) {
      return jsonResp({ error: "TMDB_API_KEY secret not configured" }, 500);
    }

    // 2. Cache miss -> fetch TMDB once
    const type = isSeries ? "tv" : "movie";
    const yearParam =
      year > 1900 && year < 2100
        ? isSeries
          ? `&first_air_date_year=${year}`
          : `&year=${year}`
        : "";
    const searchUrl = `${TMDB_BASE}/search/${type}?api_key=${tmdbKey}&query=${encodeURIComponent(cleanTitle)}${yearParam}&include_adult=false`;
    const searchRes = await fetch(searchUrl);
    if (!searchRes.ok) {
      return jsonResp({ error: `TMDB search failed (${searchRes.status})` }, 502);
    }
    const searchData = await searchRes.json();
    const first = searchData?.results?.[0];
    if (!first?.id) {
      return jsonResp({ cached: false, tmdb_meta: null, rating_reason: "" }, 404);
    }

    const append = isSeries
      ? "content_ratings,credits,videos,keywords,similar"
      : "release_dates,credits,videos,keywords,similar";
    const detailUrl = `${TMDB_BASE}/${type}/${first.id}?api_key=${tmdbKey}&append_to_response=${append}`;
    const detailRes = await fetch(detailUrl);
    if (!detailRes.ok) {
      return jsonResp({ error: `TMDB detail failed (${detailRes.status})` }, 502);
    }
    const d = await detailRes.json();

    const resolvedTitle = String((isSeries ? d?.name : d?.title) ?? cleanTitle).trim();
    const resolvedNorm = normTitle(resolvedTitle) || norm;
    const dateStr = String((isSeries ? d?.first_air_date : d?.release_date) ?? "");
    const resolvedYear = parseInt(dateStr.slice(0, 4), 10) || year;
    const resolvedKey = `${resolvedNorm}:${resolvedYear}`;

    const genres = (d?.genres ?? [])
      .slice(0, 4)
      .map((g: any) => String(g?.name ?? "").trim())
      .filter(Boolean);
    const cast = (d?.credits?.cast ?? [])
      .slice(0, 4)
      .map((c: any) => String(c?.name ?? "").trim())
      .filter(Boolean);
    let director = "";
    for (const c of d?.credits?.crew ?? []) {
      if (c?.job === "Director" || c?.job === "Series Director") {
        director = String(c?.name ?? "").trim();
        if (director) break;
      }
    }
    if (!director && isSeries) {
      director = String(d?.created_by?.[0]?.name ?? "").trim();
    }
    const simNorms: string[] = [];
    for (const s of (d?.similar?.results ?? []).slice(0, 14)) {
      const sn = normTitle(String((isSeries ? s?.name : s?.title) ?? ""));
      if (sn && !simNorms.includes(sn)) simNorms.push(sn);
    }

    const tmdbMeta = {
      id: Number(d.id),
      t: resolvedTitle,
      n: resolvedNorm,
      y: resolvedYear,
      m: type,
      r: Number(Number(d?.vote_average ?? 0).toFixed(1)),
      vc: Number(d?.vote_count ?? 0),
      cert: extractCert(d, isSeries),
      tag: String(d?.tagline ?? "").trim(),
      rt: isSeries ? 0 : Number(d?.runtime ?? 0),
      sc: isSeries ? Number(d?.number_of_seasons ?? 0) : 0,
      ov: String(d?.overview ?? "").trim().slice(0, 500),
      bd: d?.backdrop_path ? String(d.backdrop_path) : "",
      p: d?.poster_path ? String(d.poster_path) : "",
      g: genres,
      cast,
      dir: director,
      tr: extractTrailer(d),
      adv: extractAdvisories(d),
      sim: simNorms,
    };

    // 3. Upsert into public.magpie_titles (preserving any existing rating_reason)
    let existingReason = "";
    if (supabaseUrl && serviceKey) {
      const checkRes = await fetch(
        `${supabaseUrl}/rest/v1/magpie_titles?key=eq.${encodeURIComponent(resolvedKey)}&select=rating_reason,status&limit=1`,
        { headers: restHeaders },
      );
      if (checkRes.ok) {
        const rows = await checkRes.json();
        existingReason = String(rows?.[0]?.rating_reason ?? "");
      }

      await fetch(`${supabaseUrl}/rest/v1/magpie_titles?on_conflict=key`, {
        method: "POST",
        headers: { ...restHeaders, Prefer: "resolution=merge-duplicates,return=minimal" },
        body: JSON.stringify({
          key: resolvedKey,
          title: resolvedTitle,
          year: resolvedYear,
          is_series: isSeries,
          tmdb_meta: tmdbMeta,
          status: existingReason || isSeries ? "done" : "pending",
        }),
      });
    }

    return jsonResp({
      cached: false,
      key: resolvedKey,
      tmdb_meta: tmdbMeta,
      rating_reason: existingReason,
    });
  } catch (err) {
    return jsonResp({ error: String(err) }, 500);
  }
});
