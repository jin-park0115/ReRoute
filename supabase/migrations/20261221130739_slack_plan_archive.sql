-- #328. 감지 결과는 여행 행과 함께 삭제하되 일정·승인 버전과 별개로 갱신한다.
alter table public.trip_memory
    add column slack_plans jsonb not null default '[]'::jsonb
        check (jsonb_typeof(slack_plans) = 'array' and jsonb_array_length(slack_plans) <= 100
               and octet_length(slack_plans::text) <= 262144),
    add column slack_plan_writer text check (slack_plan_writer ~ '^[0-9a-f]{64}$');
grant update (slack_plans, slack_plan_writer) on public.trip_memory to authenticated;

-- 소유자도 종료된 여행의 기록이나 쓰기 권한을 바꾸지 못한다.
create function public.guard_finished_slack_plans() returns trigger
language plpgsql security invoker set search_path = '' as $$
begin
    if old.finished_at is not null then
        raise exception 'finished trip is read-only';
    end if;
    return new;
end $$;
revoke execute on function public.guard_finished_slack_plans() from public, anon, authenticated;
create trigger guard_finished_slack_plans before update of slack_plans, slack_plan_writer
    on public.trip_memory for each row execute function public.guard_finished_slack_plans();

-- 로그인 JWT는 감지 작업에 넘기지 않는다. 로그인한 소유자만 RLS를 거쳐
-- 감지 시작 시 생성한 256비트 임시 키의 해시를 등록할 수 있다.
create schema if not exists reroute_slack;
revoke all on schema reroute_slack from public, anon, authenticated;
grant usage on schema reroute_slack to anon;

create function reroute_slack.write_plans(p_owner uuid, p_trip uuid, p_key text, p_plans jsonb)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
    if auth.uid() is not null or p_key is null or p_key !~ '^[0-9a-f]{64}$'
        or p_plans is null or jsonb_typeof(p_plans) <> 'array' then
        return false;
    end if;
    update public.trip_memory set slack_plans = p_plans
        where id = p_trip and user_id = p_owner and finished_at is null
          and scenario_id <> 'kac-monitor-v1'
          and slack_plan_writer = encode(sha256(convert_to(p_key, 'UTF8')), 'hex');
    return found;
end $$;
revoke all on function reroute_slack.write_plans(uuid,uuid,text,jsonb) from public, authenticated, anon;
grant execute on function reroute_slack.write_plans(uuid,uuid,text,jsonb) to anon;

-- 공개 API는 쓰기 성공 여부만 돌려준다. anon에는 테이블 접근 권한을 주지 않는다.
create function public.save_slack_plans(p_owner uuid, p_trip uuid, p_key text, p_plans jsonb)
returns boolean language sql security invoker set search_path = '' as $$
    select reroute_slack.write_plans(p_owner, p_trip, p_key, p_plans);
$$;
revoke all on function public.save_slack_plans(uuid,uuid,text,jsonb) from public, authenticated, anon;
grant execute on function public.save_slack_plans(uuid,uuid,text,jsonb) to anon;
