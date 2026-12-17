-- #188 trip_memory의 소유자/RLS와 독립된 단일 Gmail 수신 서버용 상태.
-- 전용 토큰은 SQL Editor에서만 확인한다. 관리자 키를 Render에 배포하지 않는다.
create schema if not exists reroute_kac;
revoke all on schema reroute_kac from public, anon, authenticated;
create table reroute_kac.config (
    singleton boolean primary key default true check(singleton),
    token text not null default (gen_random_uuid()::text || gen_random_uuid()::text)
);
insert into reroute_kac.config default values;
create table reroute_kac.watch (
    id text primary key,
    value jsonb not null,
    updated_at timestamptz not null default now()
);
create table reroute_kac.budget (
    day date primary key,
    used integer not null,
    last_call timestamptz not null
);
-- PostgREST 한정 진입점. 앱의 publishable key만으로는 조회·변경할 수 없다.
create function public.kac_monitor(p_token text, op text, flight_id text default null,
                                   payload jsonb default null, cap integer default 5000)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    today date := (now() at time zone 'Asia/Seoul')::date;
    n integer;
begin
    if not exists (select 1 from reroute_kac.config where token = p_token) then
        raise insufficient_privilege;
    end if;
    if op = 'load' then
        delete from reroute_kac.watch where left(id,8) < to_char(today,'YYYYMMDD');
        delete from reroute_kac.budget where day < today - 1;
        return jsonb_build_object('watches', coalesce((select jsonb_agg(value) from reroute_kac.watch),'[]'),
                                  'used',coalesce((select used from reroute_kac.budget where day=today),0));
    elsif op = 'save' and flight_id ~ '^[0-9]{8}-[A-Z0-9]{5,6}-[A-Z]{3}-[A-Z]{3}$'
          and octet_length(payload::text) <= 4096 then
        insert into reroute_kac.watch(id,value) values(flight_id,payload)
        on conflict(id) do update set value=excluded.value,updated_at=now();
        return 'true'::jsonb;
    elsif op = 'reserve' and cap > 0 then
        insert into reroute_kac.budget as b(day,used,last_call) values(today,1,clock_timestamp())
        on conflict(day) do update set used=b.used+1,last_call=clock_timestamp()
        where b.used < cap and b.last_call <= clock_timestamp()-interval '1 second'
        returning used into n;
        return jsonb_build_object('reserved', n is not null,
            'used', (select used from reroute_kac.budget where day=today));
    end if;
    raise invalid_parameter_value;
end $$;
revoke all on function public.kac_monitor(text,text,text,jsonb,integer) from public, authenticated;
grant execute on function public.kac_monitor(text,text,text,jsonb,integer) to anon;
