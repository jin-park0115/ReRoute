-- 로컬 테스트 DB 전용. 서버 전용 권한, 소유자, 만료, 중지와 종료를 검사하고 되돌린다.
begin;
do $$
declare
    u uuid := gen_random_uuid();
    tr uuid := gen_random_uuid();
    writer text := repeat('5',64);
    h text := encode(sha256(convert_to(writer,'UTF8')),'hex');
    token text := (select c.token from reroute_slack.recovery_config c);
    a jsonb := jsonb_build_object('owner',u,'trip',tr,'writer',h,'sealed',repeat('x',100),'key',writer);
begin
    insert into auth.users(id) values(u);
    insert into public.trip_memory(id,user_id,scenario_id,slack_plan_writer) values(tr,u,'custom',h);
    perform set_config('request.jwt.claim.sub',u::text,true);
    set local role authenticated;
    assert not has_function_privilege('reroute_slack.recovery_active(text,jsonb)', 'EXECUTE');
    assert not has_table_privilege('reroute_slack.recovery','SELECT');
    assert not has_table_privilege('reroute_slack.recovery_config','SELECT');
    begin
        perform public.slack_recovery('wrong','get',a);
        raise exception 'bad secret allowed';
    exception when insufficient_privilege then null; end;
    assert public.slack_recovery(token,'enroll',a)='true';
    assert public.slack_recovery(token,'get',a)->>'sealed'=repeat('x',100);
    perform set_config('request.jwt.claim.sub',gen_random_uuid()::text,true);
    begin
        perform public.slack_recovery(token,'get',a);
        raise exception 'wrong owner allowed';
    exception when insufficient_privilege then null; end;
    perform set_config('request.jwt.claim.sub','',true);
    set local role anon;
    assert has_function_privilege('reroute_slack.recovery_active(text,jsonb)', 'EXECUTE');
    assert not has_table_privilege('reroute_slack.recovery','SELECT');
    begin
        perform public.slack_recovery(token,'get',a);
        raise exception 'anon allowed';
    exception when insufficient_privilege then null; end;
    assert public.slack_recovery(token,'active',a)='true';
    assert public.slack_recovery('wrong','active',a)='false';
    assert public.slack_recovery(token,'active',a||'{"key":"bad"}'::jsonb)='false';
    assert public.slack_recovery(token,'active',a||jsonb_build_object('owner',gen_random_uuid()))='false';
    assert public.slack_recovery(token,'checkpoint',a||'{"key":"bad"}'::jsonb)='false';
    assert public.slack_recovery(token,'checkpoint',a)='true';
    reset role;
    update public.trip_memory set slack_plan_writer=null where id=tr;
    assert not exists(select 1 from reroute_slack.recovery);
    assert public.slack_recovery(token,'active',a)='false';
    assert public.slack_recovery(token,'checkpoint',a)='false';
    perform set_config('request.jwt.claim.sub',u::text,true);
    update public.trip_memory set slack_plan_writer=h where id=tr;
    assert public.slack_recovery(token,'enroll',a)='true';
    update reroute_slack.recovery set expires_at=now()-interval '1 minute';
    assert public.slack_recovery(token,'get',a)->>'sealed' is null;
    perform set_config('request.jwt.claim.sub','',true);
    assert public.slack_recovery(token,'active',a)='false';
    update reroute_slack.recovery set expires_at=now()+interval '1 day' where trip_id=tr;
    update public.trip_memory set finished_at=now() where id=tr;
    assert public.slack_recovery(token,'active',a)='false';
    perform set_config('request.jwt.claim.sub',u::text,true);
    assert not exists(select 1 from reroute_slack.recovery);
    assert public.slack_recovery(token,'enroll',a)='false';
end $$;
rollback;
