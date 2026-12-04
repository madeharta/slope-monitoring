-- Apply once to slope_iot, after migration 036. No changes to PPK/other modules.
BEGIN;
SET LOCAL lock_timeout = '5s';
-- Fail closed if legacy soil has been provisioned since the last acceptance.
LOCK TABLE public.environmental_stations, public.soil_observations IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM public.soil_observations) OR EXISTS (SELECT 1 FROM public.environmental_stations WHERE station_type='soil') THEN
 RAISE EXCEPTION 'Legacy soil records exist: explicit migration required before 037'; END IF;
END $$;
CREATE TABLE public.environmental_station_types (
 type_code text PRIMARY KEY CHECK (type_code ~ '^[a-z][a-z0-9_]{0,63}$'),
 display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 200),
 data_source text NOT NULL CHECK (data_source IN ('weather_underground','magris_api')),
 UNIQUE (type_code,data_source)
);
INSERT INTO public.environmental_station_types VALUES
 ('weather','Weather Station','weather_underground'),('soil','Soil Sensor','magris_api');
-- Both v036 checks constrain station_type: discover their names from the catalog.
DO $$
DECLARE item record; n integer := 0;
BEGIN
 FOR item IN SELECT conname, pg_get_constraintdef(oid) AS definition
  FROM pg_constraint WHERE conrelid='public.environmental_stations'::regclass AND contype='c'
 LOOP
  IF item.definition LIKE '%station_type%' THEN
   IF item.definition NOT LIKE '%weather%' OR item.definition NOT LIKE '%soil%' THEN
    RAISE EXCEPTION 'Unexpected station_type check: %', item.conname;
   END IF;
   EXECUTE format('ALTER TABLE public.environmental_stations DROP CONSTRAINT %I',item.conname);
   n := n + 1;
  END IF;
 END LOOP;
 IF n <> 2 THEN RAISE EXCEPTION 'Expected two migration 036 station_type checks, got %',n; END IF;
END $$;
ALTER TABLE public.environmental_stations
 ADD CONSTRAINT environmental_stations_type_source_fk FOREIGN KEY(station_type,data_source)
 REFERENCES public.environmental_station_types(type_code,data_source),
 ADD CONSTRAINT environmental_stations_source_credential_check CHECK (
 (data_source='weather_underground' AND ingest_token_sha256 IS NULL) OR
 (data_source='magris_api' AND ingest_token_sha256 IS NOT NULL));
CREATE TABLE public.environmental_station_metrics (
 type_code text NOT NULL REFERENCES public.environmental_station_types(type_code),
 metric_code text NOT NULL CHECK (metric_code ~ '^[A-Za-z][A-Za-z0-9_]{0,63}$'),
 display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 200),
 unit text NOT NULL CHECK (length(btrim(unit)) BETWEEN 1 AND 32),
 min_value double precision CHECK (min_value > '-Infinity'::float8 AND min_value < 'Infinity'::float8),
 max_value double precision CHECK (max_value > '-Infinity'::float8 AND max_value < 'Infinity'::float8),
 qc_min_value double precision CHECK(qc_min_value > '-Infinity'::float8 AND qc_min_value < 'Infinity'::float8),
 qc_max_value double precision CHECK(qc_max_value > '-Infinity'::float8 AND qc_max_value < 'Infinity'::float8),
 display_precision integer NOT NULL DEFAULT 2 CHECK(display_precision BETWEEN 0 AND 10),
 description text,
 CHECK (qc_min_value IS NULL OR qc_max_value IS NULL OR qc_min_value <= qc_max_value),
 CHECK (min_value IS NULL OR max_value IS NULL OR min_value <= max_value),
 PRIMARY KEY(type_code,metric_code)
);
INSERT INTO public.environmental_station_metrics(type_code,metric_code,display_name,unit,min_value,max_value) VALUES
 ('soil','temperature_c','Temperature','°C',NULL,NULL),
 ('soil','moisture_pct','Moisture Content','%',0,100);
-- Weather Underground retains its existing native charts and units; not generic ingestion.
ALTER TABLE public.environmental_stations ADD UNIQUE (station_id, station_type);
ALTER TABLE public.environmental_stations ADD COLUMN expected_interval_seconds integer NOT NULL DEFAULT 900 CHECK(expected_interval_seconds BETWEEN 1 AND 86400), ADD COLUMN metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(metadata)='object');
CREATE TABLE public.environmental_station_schemas (
 station_id text NOT NULL, schema_version integer NOT NULL CHECK(schema_version > 0),
 type_code text NOT NULL, activated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(station_id,schema_version), UNIQUE(station_id,schema_version,type_code),
 FOREIGN KEY(station_id,type_code) REFERENCES public.environmental_stations(station_id,station_type)
);
CREATE TABLE public.environmental_station_measurements (
 station_id text NOT NULL, schema_version integer NOT NULL, type_code text NOT NULL, metric_code text NOT NULL,
 PRIMARY KEY(station_id,schema_version,metric_code),
 FOREIGN KEY(station_id,schema_version,type_code) REFERENCES public.environmental_station_schemas(station_id,schema_version,type_code),
 FOREIGN KEY(type_code,metric_code) REFERENCES public.environmental_station_metrics(type_code,metric_code)
);
CREATE TABLE public.environmental_observations (
 station_id text NOT NULL REFERENCES public.environmental_stations(station_id),
 schema_version integer NOT NULL,
 observed_at timestamptz NOT NULL,
 measurements jsonb NOT NULL CHECK (jsonb_typeof(measurements)='object' AND measurements <> '{}'::jsonb),
 quality_flags jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(quality_flags)='object'),
 received_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(station_id,schema_version) REFERENCES public.environmental_station_schemas(station_id,schema_version),
 PRIMARY KEY(station_id,observed_at)
);
CREATE INDEX environmental_observations_station_received_idx ON public.environmental_observations(station_id,received_at DESC);
CREATE TABLE public.environmental_audit_logs (
 audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 actor_id text NOT NULL,
 action text NOT NULL,
 subject text NOT NULL,
 details jsonb NOT NULL DEFAULT '{}'::jsonb,
 created_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
