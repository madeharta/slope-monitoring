-- Execute within the same transaction as 037 on Biznet (strip its final COMMIT).
GRANT SELECT, INSERT ON public.environmental_station_types, public.environmental_station_metrics TO landslidemon_api;
GRANT INSERT ON public.environmental_stations TO landslidemon_api;
GRANT UPDATE (station_name,is_active,ingest_token_sha256,expected_interval_seconds,metadata) ON public.environmental_stations TO landslidemon_api;
GRANT SELECT, INSERT ON public.environmental_observations, public.environmental_audit_logs TO landslidemon_api;
GRANT USAGE ON SEQUENCE public.environmental_audit_logs_audit_id_seq TO landslidemon_api;
GRANT SELECT, INSERT ON public.environmental_station_schemas, public.environmental_station_measurements TO landslidemon_api;
GRANT SELECT ON public.wu_weather_observations TO landslidemon_api;
