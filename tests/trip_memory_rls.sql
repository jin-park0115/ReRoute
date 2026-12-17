-- 로컬의 빈 PostgreSQL에서만 실행한다. 테스트용 auth 스키마와 역할은 모두 롤백한다.
begin;
create role anon;
create role authenticated;
create schema auth;
create table auth.users (id uuid primary key);
create function auth.uid() returns uuid language sql stable as
$$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema auth to authenticated;
insert into auth.users values ('00000000-0000-4000-8000-000000000001'), ('00000000-0000-4000-8000-000000000002');
\ir ../supabase/migrations/202612160001_trip_memory.sql
set local role authenticated;
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000001';
insert into public.trip_memory (scenario_id, memory) values ('S5','{}') returning id as trip_a \gset
update public.trip_memory set memory = '{"options":{"max_extra_cost":45000}}', revision = 1
    where id = :'trip_a' and revision = 0;
do $$
begin
    if (select count(*) from public.trip_memory where revision = 1) <> 1 then
        raise exception '본인 업데이트 실패';
    end if;
    begin
        update public.trip_memory set user_id = '00000000-0000-4000-8000-000000000002';
        raise exception '소유자 변경 허용';
    exception when insufficient_privilege then null;
    end;
end $$;
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000002';
do $$
begin
    if exists (select from public.trip_memory) then raise exception '타인 조회 허용'; end if;
    update public.trip_memory set memory = '{}';
    if found then raise exception '타인 수정 허용'; end if;
    begin
        insert into public.trip_memory (user_id, scenario_id)
            values ('00000000-0000-4000-8000-000000000001', 'S5');
        raise exception '소유자 사칭 허용';
    exception when insufficient_privilege then null;
    end;
end $$;
insert into public.trip_memory (scenario_id, memory) values ('S5','{}');
set local role anon;
do $$
begin
    perform * from public.trip_memory;
    raise exception '미인증 조회 허용';
exception when insufficient_privilege then null;
end $$;
reset role;
do $$
begin
    if (select count(distinct user_id) from public.trip_memory) <> 2 then
        raise exception '서로 다른 사용자 저장 실패';
    end if;
end $$;
rollback;
