-- 배포 채팅의 실제 모델 호출을 하루(UTC) 100회로 묶는다. 서버가 잠들거나 재시작해도 유지된다.
-- 표는 직접 읽거나 쓸 수 없고, 아래 함수로 한 건씩만 늘린다. 줄이는 함수는 두지 않는다.
create table public.chat_llm_budget (
    day date primary key,
    calls integer not null default 0 check (calls >= 0)
);
alter table public.chat_llm_budget enable row level security;
revoke all on table public.chat_llm_budget from public, anon, authenticated;

-- 상한(100)은 reroute/api.py DAILY_LLM_CALLS와 같아야 한다. 남았으면 1을 더하고 true, 다 썼으면 false.
create function public.reserve_chat_llm_call() returns boolean
language plpgsql security definer set search_path = '' as $$
declare
    used integer;
begin
    if auth.uid() is null then
        return false;
    end if;
    insert into public.chat_llm_budget as b (day, calls)
        values ((now() at time zone 'utc')::date, 1)
        on conflict (day) do update set calls = b.calls + 1 where b.calls < 100
        returning b.calls into used;
    return used is not null;
end $$;
revoke execute on function public.reserve_chat_llm_call() from public, anon;
grant execute on function public.reserve_chat_llm_call() to authenticated;
