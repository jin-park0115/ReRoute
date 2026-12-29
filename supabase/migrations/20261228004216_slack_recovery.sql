-- 여행·기획 데이터와 분리. 토큰과 방, 시작 범위, 읽기 위치는 서버에서 함께 암호화한다.
create table reroute_slack.recovery_config (
    singleton boolean primary key default true check (singleton),
    token text not null default (gen_random_uuid()::text || gen_random_uuid()::text)
);
insert into reroute_slack.recovery_config default values;
create table reroute_slack.recovery (
    trip_id uuid primary key references public.trip_memory(id) on delete cascade,
    sealed text not null check (octet_length(sealed) between 100 and 524288),
    expires_at timestamptz not null default now() + interval '7 days'
);
alter table reroute_slack.recovery_config enable row level security;
alter table reroute_slack.recovery enable row level security;
revoke all on reroute_slack.recovery_config, reroute_slack.recovery from public, anon, authenticated;

-- 감지 중지, 재등록, 여행 종료·숨김은 여행과 같은 트랜잭션에서 즉시 폐기한다.
create function reroute_slack.clear_recovery() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
    delete from reroute_slack.recovery where trip_id = old.id;
    return new;
end $$;
revoke execute on function reroute_slack.clear_recovery() from public, anon, authenticated;
create trigger clear_slack_recovery after update on public.trip_memory for each row
    when (new.slack_plan_writer is distinct from old.slack_plan_writer or new.finished_at is not null
          or new.itinerary->>'hidden' = 'true' or new.user_id is distinct from old.user_id)
    execute function reroute_slack.clear_recovery();

-- 등록·복원은 로그인한 소유자 + 서버 비밀값. 백그라운드 저장은 JWT 없이 기존 기획 쓰기 키까지 검사한다.
create function reroute_slack.recover(p_token text, op text, args jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    trip uuid := (args->>'trip')::uuid;
    owner_id uuid := (args->>'owner')::uuid;
    result text;
begin
    if not exists (select from reroute_slack.recovery_config where token = p_token) then
        raise insufficient_privilege;
    end if;
    if op = 'checkpoint' then
        if auth.uid() is not null or args->>'key' is null then raise insufficient_privilege; end if;
    elsif auth.uid() is null or auth.uid() is distinct from owner_id then
        raise insufficient_privilege;
    end if;
    perform 1 from public.trip_memory t
        where t.id = trip and t.user_id = owner_id and t.finished_at is null
          and t.scenario_id <> 'kac-monitor-v1' and t.itinerary->>'hidden' is distinct from 'true'
          and t.slack_plan_writer = case when op = 'checkpoint'
              then encode(sha256(convert_to(args->>'key', 'UTF8')), 'hex') else args->>'writer' end
        for update;
    if not found then return 'false'::jsonb; end if;
    if op = 'get' then
        select sealed into result from reroute_slack.recovery where trip_id = trip and expires_at > now();
        return jsonb_build_object('sealed', result);
    elsif op = 'enroll' then
        insert into reroute_slack.recovery(trip_id, sealed) values (trip, args->>'sealed')
            on conflict do nothing;
    elsif op = 'checkpoint' then
        update reroute_slack.recovery set sealed = args->>'sealed'
            where trip_id = trip and expires_at > now();
    else
        raise invalid_parameter_value;
    end if;
    return to_jsonb(found);
end $$;

create function public.slack_recovery(p_token text, op text, args jsonb)
returns jsonb language sql security invoker set search_path = ''
as $$ select reroute_slack.recover(p_token, op, args) $$;
revoke all on function reroute_slack.recover(text,text,jsonb) from public, anon, authenticated;
revoke all on function public.slack_recovery(text,text,jsonb) from public, anon, authenticated;
grant usage on schema reroute_slack to authenticated;
grant execute on function reroute_slack.recover(text,text,jsonb) to anon, authenticated;
grant execute on function public.slack_recovery(text,text,jsonb) to anon, authenticated;

select cron.schedule('reroute-expire-slack-recovery', '* * * * *', $job$
    delete from reroute_slack.recovery where expires_at <= now();
$job$);
