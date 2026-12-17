-- #168 · #199. 온보딩 첫 화면에서 고른 네 가지 성향만 사용자 기본값으로 저장한다.
create table public.travel_preferences (
    user_id uuid primary key default auth.uid() references auth.users(id) on delete cascade,
    options jsonb not null default '{}' check (
        jsonb_typeof(options) = 'object' and octet_length(options::text) <= 2048
        and options - array['max_extra_cost','decide_style','buffer_min','allow_flight_change'] = '{}'::jsonb
        and (not options ? 'max_extra_cost' or (jsonb_typeof(options->'max_extra_cost') = 'number'
            and options->>'max_extra_cost' ~ '^[0-9]+$'))
        and (not options ? 'buffer_min' or options->'buffer_min' in ('0','15','30'))
        and (not options ? 'decide_style' or options->'decide_style' in ('"pick"','"compare"'))
        and (not options ? 'allow_flight_change' or jsonb_typeof(options->'allow_flight_change') = 'boolean')
    ),
    revision integer not null default 0 check (revision >= 0)
);
alter table public.travel_preferences enable row level security;
revoke all on public.travel_preferences from public, anon, authenticated;
grant select, insert (options), update (options, revision) on public.travel_preferences to authenticated;
create policy own_preferences on public.travel_preferences for all to authenticated
    using (user_id = (select auth.uid())) with check (user_id = (select auth.uid()));

-- 여행과 공통 취향 중 하나라도 오래된 버전이면 온보딩 완료까지 전부 취소한다.
create function public.save_travel_onboarding(
    p_trip uuid, p_revision bigint, p_memory jsonb, p_shared_revision integer, p_shared jsonb
) returns setof public.trip_memory
language plpgsql security invoker set search_path = '' as $$
declare
    saved public.trip_memory;
begin
    update public.trip_memory set memory = p_memory, revision = revision + 1
        where user_id = auth.uid() and id = p_trip and revision = p_revision and scenario_id <> 'kac-monitor-v1'
        returning * into saved;
    if not found then raise sqlstate 'PT412' using message = 'trip changed'; end if;
    if p_shared <> '{}'::jsonb then
        if p_shared_revision = -1 then
            insert into public.travel_preferences(options) values (p_shared) on conflict (user_id) do nothing;
        else
            update public.travel_preferences set options = options || p_shared, revision = revision + 1
                where user_id = auth.uid() and revision = p_shared_revision;
        end if;
        if not found then raise sqlstate 'PT412' using message = 'preferences changed'; end if;
    end if;
    insert into public.user_onboarding (onboarding_done) values (true) on conflict (user_id) do nothing;
    return next saved;
end $$;
revoke execute on function public.save_travel_onboarding(uuid,bigint,jsonb,integer,jsonb) from public, anon;
grant execute on function public.save_travel_onboarding(uuid,bigint,jsonb,integer,jsonb) to authenticated;
