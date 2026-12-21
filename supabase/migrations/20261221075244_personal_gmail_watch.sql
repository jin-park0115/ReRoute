-- 개인 Gmail 감지 전용. 여행을 읽는 사용자 JWT와 관리 키를 작업자에 전달하지 않는다.
create schema reroute_gmail;
revoke all on schema reroute_gmail from public, anon, authenticated;
create table reroute_gmail.config (
    singleton boolean primary key default true check (singleton),
    token text not null default (gen_random_uuid()::text || gen_random_uuid()::text)
);
insert into reroute_gmail.config default values;

create table reroute_gmail.watch (
    id text primary key check (id ~ '^[a-f0-9]{64}$'),
    trip_id uuid unique not null references public.trip_memory(id) on delete cascade,
    mailbox text not null check (mailbox ~ '^[a-f0-9]{64}$'),
    sealed text not null check (octet_length(sealed) between 100 and 1048576),
    expires double precision not null,
    due double precision not null default 0,
    signal numeric(20,0) not null,
    cursor numeric(20,0) not null,
    failed boolean not null default false,
    paused boolean not null default false,
    revision uuid not null default gen_random_uuid(),
    lease_until double precision not null default 0
);
create index gmail_mailbox on reroute_gmail.watch(mailbox);
create index gmail_due on reroute_gmail.watch(due) where not paused;
alter table reroute_gmail.config enable row level security;
alter table reroute_gmail.watch enable row level security;
revoke all on all tables in schema reroute_gmail from public, anon, authenticated;

-- 감지 해제·재등록 뒤 늦게 끝난 작업은 revision이 달라 저장하지 않는다.
create function reroute_gmail.run(p_token text, op text, args jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    ts double precision := extract(epoch from now());
    uid text := args->>'id';
    box text := args->>'mailbox';
    w reroute_gmail.watch;
begin
    if not exists (select from reroute_gmail.config where token = p_token) then
        raise insufficient_privilege;
    end if;
    if op = 'get' then
        select * into w from reroute_gmail.watch where id = uid and expires > ts;
    elsif op = 'enroll' then
        perform 1 from public.trip_memory where id = (args->>'trip')::uuid
            and user_id = (args->>'owner')::uuid and finished_at is null
            and itinerary->>'clock' = 'gmail' for update;
        if not found then return 'false'::jsonb; end if;
        delete from reroute_gmail.watch where id = uid and expires <= ts;
        if args->>'revision' is null then
            insert into reroute_gmail.watch(id, trip_id, mailbox, sealed, expires, signal, cursor)
            values (uid, (args->>'trip')::uuid, box, args->>'sealed', ts + 604800,
                    (args->>'cursor')::numeric, (args->>'cursor')::numeric)
            on conflict do nothing;
        else
            update reroute_gmail.watch set sealed = args->>'sealed', expires = ts + 604800,
                due = 0, failed = false, paused = false, revision = gen_random_uuid(), lease_until = 0
            where id = uid and mailbox = box and trip_id = (args->>'trip')::uuid
                and revision = (args->>'revision')::uuid;
        end if;
        return to_jsonb(found);
    elsif op = 'signal' then
        update reroute_gmail.watch set signal = (args->>'number')::numeric, due = 0
        where mailbox = box and expires > ts and not paused
            and greatest(signal, cursor) < (args->>'number')::numeric;
        return to_jsonb(found);
    elsif op = 'due' then
        return (select coalesce(jsonb_agg(q.id), '[]') from (
            select id from reroute_gmail.watch where not paused and due <= ts
                and lease_until <= ts and expires > ts order by due limit 50
        ) q);
    elsif op = 'claim' then
        update reroute_gmail.watch as j set revision = gen_random_uuid(), lease_until = ts + 120
        where id = uid and not paused and due <= ts and lease_until <= ts and expires > ts
            and exists (select from public.trip_memory t where t.id = j.trip_id and t.finished_at is null)
        returning * into w;
    elsif op = 'save' then
        update reroute_gmail.watch set sealed = args->>'sealed', cursor = (args->>'cursor')::numeric,
            failed = (args->>'failed')::boolean, paused = (args->>'paused')::boolean,
            due = case when signal > (args->>'signal')::numeric then 0 else ts + (args->>'delay')::int end,
            revision = gen_random_uuid(), lease_until = 0
        where id = uid and expires > ts and revision = (args->>'revision')::uuid
            and cursor <= (args->>'cursor')::numeric;
        return to_jsonb(found);
    elsif op = 'remove' then
        delete from reroute_gmail.watch where id = uid returning * into w;
        if w.expires <= ts or exists (select from reroute_gmail.watch
                where mailbox = w.mailbox and expires > ts and not paused) then
            return null;
        end if;
    else
        raise invalid_parameter_value;
    end if;
    if w.id is null then return null; end if;
    return jsonb_build_object('id',w.id,'mailbox',w.mailbox,'sealed',w.sealed,'expires',w.expires,
        'signal',w.signal::text,'cursor',w.cursor::text,'failed',w.failed,'revision',w.revision)
        -- 감지 작업을 선점한 서버만 해당 여행의 최신 일정과 설정을 읽는다.
        || case when op = 'claim' then (
            select jsonb_build_object(
                'itinerary', t.itinerary - 'schedule_log' - 'vendor_requests' - 'ride' - 'airport_taxi' - 'place_taxi',
                'memory', t.memory - 'rejections' - 'cleared', 'shared', coalesce(p.options, '{}'::jsonb))
            from public.trip_memory t left join public.travel_preferences p on p.user_id = t.user_id
            where t.id = w.trip_id and t.finished_at is null
        ) else '{}'::jsonb end;
end $$;

-- PostgREST에는 호출자 권한 함수만 노출한다. 공개 키만으로는 감지 행에 접근할 수 없다.
create function public.gmail_watch_store(p_token text, op text, args jsonb)
returns jsonb language sql security invoker set search_path = ''
as $$ select reroute_gmail.run(p_token, op, args) $$;
revoke all on function reroute_gmail.run(text,text,jsonb) from public, anon, authenticated;
revoke all on function public.gmail_watch_store(text,text,jsonb) from public, anon, authenticated;
grant usage on schema reroute_gmail to anon;
grant execute on function reroute_gmail.run(text,text,jsonb) to anon;
grant execute on function public.gmail_watch_store(text,text,jsonb) to anon;

-- 여행 기록과 달리 감지 권한은 서버가 잠들어 있어도 만료·종료 시 별도 정리한다.
select cron.schedule('reroute-expire-gmail-watch', '* * * * *', $job$
    delete from reroute_gmail.watch w where expires <= extract(epoch from now())
        or exists (select from public.trip_memory t where t.id = w.trip_id and t.finished_at is not null);
$job$);
