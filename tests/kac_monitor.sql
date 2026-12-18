-- 빈 로컬 PostgreSQL에서만 psql -v ON_ERROR_STOP=1 -f tests/kac_monitor.sql
begin;
create role anon;
create role authenticated;
\ir ../supabase/migrations/202612170001_kac_monitor.sql
select set_config('test.kac_token',token,true) is not null from reroute_kac.config;
set local role anon;
do $$
declare
    secret text := current_setting('test.kac_token');
    id text := to_char(now() at time zone 'Asia/Seoul','YYYYMMDD') || '-KE1209-GMP-CJU';
begin
    begin
        perform * from reroute_kac.watch;
        raise exception 'anon must not read watches';
    exception when insufficient_privilege then null;
    end;
    begin
        perform public.kac_monitor('wrong','load');
        raise exception 'wrong token accepted';
    exception when insufficient_privilege then null;
    end;
    perform public.kac_monitor(secret, 'save', id, '{"test":true}'::jsonb);
    assert public.kac_monitor(secret,'load')->'watches' = '[{"test":true}]'::jsonb;
    assert public.kac_monitor(secret,'reserve',cap=>1) = '{"used":1,"reserved":true}'::jsonb;
    assert public.kac_monitor(secret,'reserve',cap=>1) = '{"used":1,"reserved":false}'::jsonb;
end $$;
rollback;
