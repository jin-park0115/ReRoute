-- 복구 작업자가 대화를 읽기 전에 권한만 확인한다. 읽은 위치나 만료 시각은 바꾸지 않는다.
create function reroute_slack.recovery_active(p_token text, args jsonb)
returns jsonb language sql stable security definer set search_path = ''
as $$
    select to_jsonb(exists (
        select 1 from reroute_slack.recovery r
        join public.trip_memory t on t.id = r.trip_id
        where auth.uid() is null
          and exists (select 1 from reroute_slack.recovery_config c where c.token = p_token)
          and t.id = (args->>'trip')::uuid and t.user_id = (args->>'owner')::uuid
          and t.finished_at is null and t.scenario_id <> 'kac-monitor-v1'
          and t.itinerary->>'hidden' is distinct from 'true' and r.expires_at > now()
          and t.slack_plan_writer = encode(sha256(convert_to(args->>'key', 'UTF8')), 'hex')
    ))
$$;
revoke all on function reroute_slack.recovery_active(text,jsonb) from public, anon, authenticated;
grant execute on function reroute_slack.recovery_active(text,jsonb) to anon;

-- 기존 등록·복원·저장 경로의 권한과 동작은 그대로 둔다.
create or replace function public.slack_recovery(p_token text, op text, args jsonb)
returns jsonb language sql security invoker set search_path = ''
as $$
    select case when op = 'active' then reroute_slack.recovery_active(p_token, args)
                else reroute_slack.recover(p_token, op, args) end
$$;
