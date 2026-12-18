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
\ir ../supabase/migrations/20261217043021_booking_review.sql
\ir ../supabase/migrations/20261217061426_travel_preferences.sql
\ir ../supabase/migrations/20261217072700_onboarding_defaults.sql
-- 로컬에는 pg_cron이 없어 등록된 SQL을 그대로 트랜잭션 안에서 실행한다.
create schema cron;
create table cron.jobs(command text);
create function cron.schedule(text,text,text) returns void language sql as $$
    insert into cron.jobs values ($3)
$$;
\ir ../supabase/migrations/20261217081115_persist_trip_history.sql
\ir ../supabase/migrations/20261218060000_chat_llm_budget.sql
set local role authenticated;
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000001';
insert into public.trip_memory (scenario_id, memory) values ('S5','{}') returning id as trip_a \gset
insert into public.user_onboarding (onboarding_done) values (true) on conflict (user_id) do nothing;
insert into public.user_onboarding (onboarding_done) values (true) on conflict (user_id) do nothing;
select id as custom_a from public.create_reviewed_trip(:'trip_a', '{}',
    '[{"source":"gmail","source_record_id":"mail-1","picked":false},
      {"source":"slack","source_record_id":"mail-1","picked":true}]') \gset
select id from public.create_reviewed_trip(:'trip_a', '{}',
    '[{"source":"gmail","source_record_id":"mail-1","picked":false}]');
do $$
begin
    if (select count(*) from public.booking_review) <> 5
        or (select count(*) from public.booking_review where not picked) <> 3
        or (select count(*) from public.user_onboarding) <> 1 then
        raise exception '예약 확인 기록 또는 온보딩 중복';
    end if;
    begin
        perform public.create_reviewed_trip(null, '{}',
            '[{"source":"other","source_record_id":"mail-1","picked":true}]');
        raise exception '유효하지 않은 입력 허용';
    exception when check_violation then null;
    end;
    if (select count(*) from public.trip_memory) <> 3 then raise exception '여행 부분 저장'; end if;
end $$;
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
select id from public.save_travel_onboarding(:'trip_a', 1, '{"options":{"preferred_transport":"taxi"}}', -1,
    '{"max_extra_cost":45000,"buffer_min":0,"decide_style":"pick","allow_flight_change":false}');
select id from public.save_travel_onboarding(:'trip_a', 2, '{"options":{"preferred_transport":"taxi"}}', 0,
    '{"max_extra_cost":30000,"checked_bag":false,"heavy_luggage":false,"preferred_transport":"taxi"}');
do $$
declare
    mine uuid := (select id from public.trip_memory where revision = 3);
begin
    if mine is null or not exists (select from public.travel_preferences where revision = 1
        and options = '{"max_extra_cost":30000,"buffer_min":0,"decide_style":"pick","allow_flight_change":false,
                        "checked_bag":false,"heavy_luggage":false,"preferred_transport":"taxi"}')
        then raise exception '일부 선택 시 공통 취향 손실'; end if;
    begin
        perform public.save_travel_onboarding(mine, 3, '{}', 0, '{"buffer_min":15}');
        raise exception '이전 버전 저장 허용';
    exception when sqlstate 'PT412' then null;
    end;
    begin
        perform public.save_travel_onboarding(mine, 3, '{}', 1, '{"max_transfers":2}');
        raise exception '여행별 항목의 공통 저장 허용';
    exception when check_violation then null;
    end;
    begin
        perform public.save_travel_onboarding(mine, 3, '{}', 1, '{"preferred_transport":"car"}');
        raise exception '알 수 없는 이동 수단 저장 허용';
    exception when check_violation then null;
    end;
    begin
        perform public.save_travel_onboarding(mine, 3, '{}', 1, '{"checked_bag":null}');
        raise exception '공통 위탁 수하물에 모름 허용';
    exception when check_violation then null;
    end;
    if not exists (select from public.trip_memory where id = mine and revision = 3
        and memory->'options'->>'preferred_transport' = 'taxi') then raise exception '여행만 부분 저장'; end if;
end $$;
select id as archived_a from public.create_trip_with_history(null, '{}',
    '[{"source":"gmail","source_record_id":"saved","picked":true}]','{"label":"제주"}') \gset
update public.trip_memory set chat_log = '[{"text":"일정"}]', finished_at = now() - interval '40 days'
    where id = :'archived_a';
do $$
begin
    if not exists (select from public.trip_memory where itinerary->>'label' = '제주'
        and jsonb_array_length(chat_log) = 1 and finished_at = now()) then raise exception '종료 시각 변조'; end if;
    begin
        update public.trip_memory set itinerary = '{}' where finished_at is not null;
        raise exception '종료된 일정 수정 허용';
    exception when raise_exception then
        if sqlerrm <> 'finished trip is read-only' then raise; end if;
    end;
    update public.trip_memory set chat_log = '[]', revision = revision + 1 where finished_at is not null;
    if not found then raise exception '종료된 여행 대화 삭제 실패'; end if;
end $$;
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000002';
select set_config('test.other_trip', :'custom_a', true);
do $$
begin
    if exists (select from public.booking_review) or exists (select from public.user_onboarding) then
        raise exception '타인 선택 조회 허용';
    end if;
    update public.booking_review set picked = true;
    if found then raise exception '타인 선택 수정 허용'; end if;
    begin
        insert into public.booking_review (trip_id, source, source_record_id, picked)
            values (current_setting('test.other_trip')::uuid, 'gmail', 'mail-2', false);
        raise exception '타인 여행에 저장 허용';
    exception when insufficient_privilege then null;
    end;
    begin
        perform public.create_reviewed_trip(current_setting('test.other_trip')::uuid, '{}', '[]');
        raise exception '다른 사용자의 여행으로 생성 허용';
    exception when insufficient_privilege then null;
    end;
    if exists (select from public.trip_memory) then raise exception '타인 조회 허용'; end if;
    if exists (select from public.travel_preferences) then raise exception '다른 계정의 공통 취향 노출'; end if;
    update public.travel_preferences set options = '{}';
    if found then raise exception '다른 계정의 공통 취향 수정'; end if;
    begin
        perform public.save_travel_onboarding(current_setting('test.other_trip')::uuid, 0, '{}', -1, '{"buffer_min":15}');
        raise exception '타인 여행에 온보딩 저장 허용';
    exception when sqlstate 'PT412' then null;
    end;
    if exists (select from public.user_onboarding) or exists (select from public.travel_preferences)
        then raise exception '권한 오류 후 온보딩 부분 저장'; end if;
    update public.trip_memory set chat_log = '[]', finished_at = now();
    if found then raise exception '타인 대화 삭제 또는 종료 허용'; end if;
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
    if has_function_privilege('public.create_reviewed_trip(uuid,jsonb,jsonb)', 'execute')
        or has_function_privilege('public.save_travel_onboarding(uuid,bigint,jsonb,integer,jsonb)', 'execute')
        or has_function_privilege('public.create_trip_with_history(uuid,jsonb,jsonb,jsonb)', 'execute')
        or has_table_privilege('public.travel_preferences', 'select')
        or has_table_privilege('public.booking_review', 'select')
        or has_table_privilege('public.user_onboarding', 'select') then
        raise exception '미인증 접근 허용';
    end if;
end $$;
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
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000001';
insert into public.trip_memory(scenario_id, finished_at) values
    ('before',now() - interval '720 hours' + interval '1 second'),
    ('active',null);
insert into public.trip_memory(scenario_id, finished_at) values
    ('expired',now() - interval '720 hours') returning id as expired_id \gset
insert into public.booking_review(user_id,trip_id,source,source_record_id,picked)
    values (auth.uid(),:'expired_id','gmail','expired',true);
set local role authenticated;
do $$
begin
    if exists(select from public.trip_memory where scenario_id = 'expired')
        or exists(select from public.booking_review where source_record_id = 'expired') then
        raise exception '만료된 여행 또는 예약 선택 조회 허용';
    end if;
end $$;
reset role;
do $$
begin
    execute (select command from cron.jobs);
    execute (select command from cron.jobs);
    if exists (select from public.trip_memory where scenario_id = 'expired')
        or exists (select from public.booking_review where source_record_id = 'expired')
        or (select count(*) from public.trip_memory where scenario_id in ('before','active')) <> 2
        or not exists (select from public.travel_preferences where options->>'checked_bag' = 'false')
        or not exists (select from public.booking_review where source_record_id = 'saved') then
        raise exception '30일 자동 삭제 범위 오류';
    end if;
end $$;
-- 채팅 모델 호출 하루 한도: 로그인 사용자는 100회까지만 잡고, 표는 직접 못 건드리며, 미인증은 못 부른다.
set local role authenticated;
set local request.jwt.claim.sub = '00000000-0000-4000-8000-000000000001';
do $$
begin
    for i in 1..100 loop
        if not public.reserve_chat_llm_call() then raise exception '한도 전에 거절'; end if;
    end loop;
    if public.reserve_chat_llm_call() then raise exception '하루 한도 초과 허용'; end if;
    begin
        update public.chat_llm_budget set calls = 0;
        raise exception '한도 표 직접 수정 허용';
    exception when insufficient_privilege then null;
    end;
end $$;
set local role anon;
do $$
begin
    perform public.reserve_chat_llm_call();
    raise exception '미인증 한도 사용 허용';
exception when insufficient_privilege then null;
end $$;
reset role;
rollback;
