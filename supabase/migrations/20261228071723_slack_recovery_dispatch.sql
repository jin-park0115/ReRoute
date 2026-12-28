-- 로그인 사용자의 등록·복원에서는 서버 전용 함수의 실행 권한을 검사하지 않는다.
-- 각 분기를 따로 준비해 기존 권한을 그대로 유지한다.
create or replace function public.slack_recovery(p_token text, op text, args jsonb)
returns jsonb language plpgsql security invoker set search_path = ''
as $$
begin
    if op = 'active' then
        return reroute_slack.recovery_active(p_token, args);
    end if;
    return reroute_slack.recover(p_token, op, args);
end $$;
