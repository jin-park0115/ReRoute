-- 로컬 전용. 기획 기록 마이그레이션을 적용한 테스트 DB에서 psql로 실행한다.
begin;
do $$
declare
    a uuid := gen_random_uuid();
    b uuid := gen_random_uuid();
    t uuid := gen_random_uuid();
    other uuid := gen_random_uuid();
    k text := repeat('1',64);
    plans jsonb := '[{"event_id":"SLK-1"}]';
begin
    assert not has_table_privilege('anon','public.trip_memory','select');
    assert not has_any_column_privilege('anon','public.trip_memory','update');
    assert not has_function_privilege('authenticated','public.save_slack_plans(uuid,uuid,text,jsonb)','execute');
    insert into auth.users(id) values (a), (b);
    insert into public.trip_memory(id,user_id,scenario_id,revision) values (t,a,'custom',3), (other,a,'custom',1);
    set local role authenticated;
    perform set_config('request.jwt.claim.sub', b::text, true);
    update public.trip_memory set slack_plan_writer = repeat('a',64) where id=t;
    assert not found;
    perform set_config('request.jwt.claim.sub', a::text, true);
    update public.trip_memory set slack_plan_writer = encode(sha256(convert_to(k,'UTF8')),'hex') where id=t;
    assert found;
    perform set_config('request.jwt.claim.sub','',true);
    set local role anon;
    assert not public.save_slack_plans(a,t,null,plans);
    assert not public.save_slack_plans(b,t,k,plans);
    assert not public.save_slack_plans(a,other,k,plans);
    assert not public.save_slack_plans(a,t,repeat('a',64),plans);
    assert public.save_slack_plans(a,t,k,plans);
    assert public.save_slack_plans(a,t,k,plans);
    set local role authenticated;
    perform set_config('request.jwt.claim.sub', a::text, true);
    assert (select slack_plans=plans and revision=3 and itinerary is null and chat_log='[]'
            from public.trip_memory where id=t);
    update public.trip_memory set memory='{"approved":true}', revision=4 where id=t and revision=3;
    assert found;
    assert (select slack_plans=plans from public.trip_memory where id=t);
    update public.trip_memory set slack_plan_writer=encode(sha256(convert_to(repeat('2',64),'UTF8')),'hex') where id=t;
    perform set_config('request.jwt.claim.sub','',true);
    set local role anon;
    assert not public.save_slack_plans(a,t,k,'[]');
    set local role authenticated;
    perform set_config('request.jwt.claim.sub', a::text, true);
    update public.trip_memory set finished_at=now() where id=t;
    begin
        update public.trip_memory set slack_plans='[]' where id=t;
        assert false;
    exception when raise_exception then
        null;
    end;
    perform set_config('request.jwt.claim.sub','',true);
    set local role anon;
    assert not public.save_slack_plans(a,t,repeat('2',64),'[]');
    reset role;
end $$;
rollback;
