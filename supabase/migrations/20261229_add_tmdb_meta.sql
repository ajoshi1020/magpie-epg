-- Add shared TMDB metadata cache column to public.magpie_titles
-- Safe to run multiple times.
alter table public.magpie_titles
  add column if not exists tmdb_meta jsonb;

comment on column public.magpie_titles.tmdb_meta is
  'Compact TMDB metadata JSON (matches CuratedVodEntry schema) cached permanently once by the tmdb-lookup Edge Function or magpie-epg.';
