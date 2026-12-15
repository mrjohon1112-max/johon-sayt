CREATE OR REPLACE FUNCTION public.claim_conveyor_lease(p_token text) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE affected integer;
BEGIN
 INSERT INTO public.radar_state(key,value) VALUES ('conveyor_lease',jsonb_build_object('token',p_token,'until',extract(epoch from now())+600))
 ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE COALESCE((radar_state.value->>'until')::numeric,0)<extract(epoch from now());
 GET DIAGNOSTICS affected=ROW_COUNT;
 RETURN affected=1;
END; $$;
REVOKE ALL ON FUNCTION public.claim_conveyor_lease(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_conveyor_lease(text) TO service_role;
CREATE OR REPLACE FUNCTION public.release_conveyor_lease(p_token text) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=public AS $$ UPDATE public.radar_state SET value=jsonb_build_object('until',0) WHERE key='conveyor_lease' AND value->>'token'=p_token; $$;
REVOKE ALL ON FUNCTION public.release_conveyor_lease(text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.release_conveyor_lease(text) TO service_role;