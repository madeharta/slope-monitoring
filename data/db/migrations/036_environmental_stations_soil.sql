-- Additive migration; apply to operational database, not PPK QA database.
BEGIN;
CREATE TABLE public.environmental_stations (
 station_id text PRIMARY KEY CHECK (station_id ~ '^[A-Za-z0-9_-]{1,64}$'),
 station_name text NOT NULL CHECK (length(station_name) BETWEEN 1 AND 200),
 station_type text NOT NULL CHECK (station_type IN ('weather','soil')),
 data_source text NOT NULL CHECK (data_source IN ('weather_underground','magris_api')),
 is_active boolean NOT NULL DEFAULT true,
 ingest_token_sha256 text UNIQUE CHECK (ingest_token_sha256 ~ '^[0-9a-f]{64}$'),
 CHECK ((station_type='weather' AND data_source='weather_underground' AND ingest_token_sha256 IS NULL) OR (station_type='soil' AND data_source='magris_api' AND ingest_token_sha256 IS NOT NULL))
);
CREATE TABLE public.soil_observations (
 observation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 station_id text NOT NULL REFERENCES public.environmental_stations(station_id),
 observed_at timestamptz NOT NULL,
 temperature_c double precision NOT NULL CHECK (temperature_c > '-Infinity'::float8 AND temperature_c < 'Infinity'::float8),
 moisture_pct double precision NOT NULL CHECK (moisture_pct BETWEEN 0 AND 100),
 received_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(station_id, observed_at)
);
INSERT INTO public.environmental_stations(station_id,station_name,station_type,data_source)
VALUES ('IBANDU103','WSDavis Bestari Saintek','weather','weather_underground'),
('IBANDU107','WS02 Bestari Saintek','weather','weather_underground');
COMMIT;
