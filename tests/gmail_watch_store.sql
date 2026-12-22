-- 로컬 전용. 마이그레이션을 적용한 테스트 DB에서 psql로 실행한다.
begin;
do $$
declare
    k text := (select token from reroute_gmail.config);
    u uuid := gen_random_uuid();
    t uuid := gen_random_uuid();
    j jsonb := jsonb_build_object('id',repeat('1',64),'trip',t,'owner',u,'mailbox',repeat('a',64),
                                 'cursor','101','sealed',repeat('x',140));
    r jsonb;
begin
    assert not has_table_privilege('anon','reroute_gmail.watch','select');
    assert not has_table_privilege('authenticated','reroute_gmail.watch','select');
    assert not has_table_privilege('anon','reroute_gmail.config','select');
    assert not has_function_privilege('authenticated','public.gmail_watch_store(text,text,jsonb)','execute');
    insert into auth.users(id) values(u);
    insert into public.trip_memory(id,user_id,scenario_id,itinerary) values(t,u,'gmail','{"clock":"gmail"}');
    set local role anon;
    begin
        perform public.gmail_watch_store('wrong','get',j);
        raise exception '토큰 검증 누락';
    exception when insufficient_privilege then null;
    end;
    assert public.gmail_watch_store(k,'enroll',j || jsonb_build_object('owner',gen_random_uuid())) = 'false';
    assert public.gmail_watch_store(k,'enroll',j) = 'true';
    assert public.gmail_watch_store(k,'enroll',j) = 'false';
    assert public.gmail_watch_store(k,'due','{}') ? (j->>'id');
    r := public.gmail_watch_store(k,'claim',j);
    assert r->>'cursor' = '101';
    assert r->'itinerary'->>'clock' = 'gmail' and r->'shared' = '{}'::jsonb;
    assert not (public.gmail_watch_store(k,'get',j) ? 'itinerary');
    assert public.gmail_watch_store(k,'claim',j) is null;
    assert public.gmail_watch_store(k,'signal',j || '{"number":"100"}') = 'false';
    assert public.gmail_watch_store(k,'signal',j || '{"number":"102"}') = 'true';
    assert public.gmail_watch_store(k,'signal',j || '{"number":"102"}') = 'false';
    assert public.gmail_watch_store(k,'save',r || '{"delay":300,"paused":false}') = 'true';
    assert public.gmail_watch_store(k,'due','{}') ? (j->>'id');
    r := public.gmail_watch_store(k,'claim',j);
    assert r->>'signal' = '102';
    assert public.gmail_watch_store(k,'remove',j) is not null;
    assert public.gmail_watch_store(k,'get',j) is null;
    assert public.gmail_watch_store(k,'enroll',j) = 'true';
    assert public.gmail_watch_store(k,'save',r || '{"delay":300,"paused":false}') = 'false';
    reset role;
    update public.trip_memory set finished_at = now() where id=t;
    assert public.gmail_watch_store(k,'claim',j) is null;
    assert public.gmail_watch_store(k,'enroll',j || jsonb_build_object('revision',
        public.gmail_watch_store(k,'get',j)->>'revision')) = 'false';
    execute (select command from cron.job where jobname='reroute-expire-gmail-watch');
    assert public.gmail_watch_store(k,'get',j) is null;
end $$;
rollback;
