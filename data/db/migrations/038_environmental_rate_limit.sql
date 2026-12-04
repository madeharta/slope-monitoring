BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE public.environmental_stations
 ADD COLUMN requests_per_minute integer NOT NULL DEFAULT 60 CHECK(requests_per_minute BETWEEN 1 AND 600),
 ADD COLUMN rate_window bigint NOT NULL DEFAULT -1,
 ADD COLUMN rate_count integer NOT NULL DEFAULT 0 CHECK(rate_count BETWEEN 0 AND 600);
GRANT UPDATE (requests_per_minute,rate_window,rate_count) ON public.environmental_stations TO landslidemon_api;
COMMIT;
