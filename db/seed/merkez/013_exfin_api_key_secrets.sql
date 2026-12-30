-- merkez_db: ExfinApi host API_KEY sırları
-- Uygulama: psql -d merkez_db -f 013_exfin_api_key_secrets.sql
--
-- Anahtar tenant_registry üzerinde tutulmaz; anon GET görmez.
-- Yazma/okuma: POST /rpc/upsert_exfin_api_key ve /rpc/get_exfin_api_key
-- Gövde register_token = exfin_provision_config.register_token

CREATE TABLE IF NOT EXISTS public.tenant_exfin_api_secrets (
  code TEXT PRIMARY KEY,
  api_key TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE public.tenant_exfin_api_secrets IS
  'EXFIN API host API_KEY. PostgREST anon tabloyu okuyamaz; RPC kayıt anahtarı ister.';

REVOKE ALL ON TABLE public.tenant_exfin_api_secrets FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    REVOKE ALL ON TABLE public.tenant_exfin_api_secrets FROM anon;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    REVOKE ALL ON TABLE public.tenant_exfin_api_secrets FROM authenticated;
  END IF;
END $$;

CREATE OR REPLACE FUNCTION public.upsert_exfin_api_key(
  p_code TEXT,
  p_api_key TEXT,
  p_register_token TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_code TEXT;
  v_key TEXT;
  v_cfg public.exfin_provision_config%ROWTYPE;
BEGIN
  v_code := lower(trim(both FROM coalesce(p_code, '')));
  v_code := regexp_replace(v_code, '[^a-z0-9_.-]', '', 'g');
  v_key := trim(both FROM coalesce(p_api_key, ''));

  IF length(v_code) < 2 THEN
    RETURN jsonb_build_object('ok', false, 'error', 'code_invalid');
  END IF;
  IF length(v_key) < 16 THEN
    RETURN jsonb_build_object('ok', false, 'error', 'api_key_invalid');
  END IF;

  SELECT * INTO v_cfg FROM public.exfin_provision_config WHERE id = 1;
  IF NOT FOUND OR coalesce(p_register_token, '') <> v_cfg.register_token THEN
    RETURN jsonb_build_object('ok', false, 'error', 'token_invalid');
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM public.tenant_registry WHERE lower(code) = v_code
  ) THEN
    RETURN jsonb_build_object('ok', false, 'error', 'tenant_not_found');
  END IF;

  INSERT INTO public.tenant_exfin_api_secrets (code, api_key, updated_at)
  VALUES (v_code, v_key, now())
  ON CONFLICT (code) DO UPDATE
    SET api_key = EXCLUDED.api_key,
        updated_at = now();

  RETURN jsonb_build_object('ok', true, 'code', v_code, 'has_key', true);
END;
$$;

CREATE OR REPLACE FUNCTION public.get_exfin_api_key(
  p_code TEXT,
  p_register_token TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  v_code TEXT;
  v_cfg public.exfin_provision_config%ROWTYPE;
  v_key TEXT;
BEGIN
  v_code := lower(trim(both FROM coalesce(p_code, '')));
  v_code := regexp_replace(v_code, '[^a-z0-9_.-]', '', 'g');

  IF length(v_code) < 2 THEN
    RETURN jsonb_build_object('ok', false, 'error', 'code_invalid');
  END IF;

  SELECT * INTO v_cfg FROM public.exfin_provision_config WHERE id = 1;
  IF NOT FOUND OR coalesce(p_register_token, '') <> v_cfg.register_token THEN
    RETURN jsonb_build_object('ok', false, 'error', 'token_invalid');
  END IF;

  SELECT api_key INTO v_key
  FROM public.tenant_exfin_api_secrets
  WHERE lower(code) = v_code
  LIMIT 1;

  IF v_key IS NULL OR length(trim(v_key)) = 0 THEN
    RETURN jsonb_build_object('ok', true, 'code', v_code, 'has_key', false);
  END IF;

  RETURN jsonb_build_object(
    'ok', true,
    'code', v_code,
    'has_key', true,
    'api_key', v_key
  );
END;
$$;

REVOKE ALL ON FUNCTION public.upsert_exfin_api_key(TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.get_exfin_api_key(TEXT, TEXT) FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    GRANT EXECUTE ON FUNCTION public.upsert_exfin_api_key(TEXT, TEXT, TEXT) TO anon;
    GRANT EXECUTE ON FUNCTION public.get_exfin_api_key(TEXT, TEXT) TO anon;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    GRANT EXECUTE ON FUNCTION public.upsert_exfin_api_key(TEXT, TEXT, TEXT) TO authenticated;
    GRANT EXECUTE ON FUNCTION public.get_exfin_api_key(TEXT, TEXT) TO authenticated;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
    GRANT EXECUTE ON FUNCTION public.upsert_exfin_api_key(TEXT, TEXT, TEXT) TO service_role;
    GRANT EXECUTE ON FUNCTION public.get_exfin_api_key(TEXT, TEXT) TO service_role;
  END IF;
END $$;

SELECT pg_notify('pgrst', 'reload schema');
