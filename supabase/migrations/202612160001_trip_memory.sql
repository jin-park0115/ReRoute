-- 한 여행의 설정과 선호를 한 행에서 함께 갱신한다. 원문과 대화는 저장하지 않는다.
create table public.trip_memory (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    scenario_id text not null check (length(scenario_id) between 1 and 80),
    memory jsonb not null default '{}'::jsonb
        check (jsonb_typeof(memory) = 'object' and octet_length(memory::text) <= 262144),
    revision bigint not null default 0 check (revision >= 0)
);

create index trip_memory_owner on public.trip_memory (user_id);
alter table public.trip_memory enable row level security;
revoke all on public.trip_memory from public, anon, authenticated;
grant select, insert (scenario_id, memory), update (memory, revision)
    on public.trip_memory to authenticated;

-- Supabase 익명 로그인 사용자도 authenticated 역할로 요청한다.
create policy own_trips on public.trip_memory
    for select to authenticated using (user_id = (select auth.uid()));
create policy create_own_trip on public.trip_memory
    for insert to authenticated with check (user_id = (select auth.uid()));
create policy change_own_trip on public.trip_memory
    for update to authenticated using (user_id = (select auth.uid()))
    with check (user_id = (select auth.uid()));
