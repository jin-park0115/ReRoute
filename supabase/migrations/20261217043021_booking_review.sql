-- #168. 사용자가 확인한 출처 식별자와 선택만 보관한다. 예약 내용과 수정값은 넣지 않는다.
create table public.booking_review (
    user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    trip_id uuid not null references public.trip_memory(id) on delete cascade,
    source text not null check (source in ('gmail', 'slack')),
    source_record_id text not null check (source_record_id ~ '^[a-zA-Z0-9_.:-]{1,128}$'),
    picked boolean not null,
    reviewed_at timestamptz not null default now(),
    primary key (user_id, trip_id, source, source_record_id)
);
create index booking_review_trip on public.booking_review (trip_id);
alter table public.booking_review enable row level security;
revoke all on public.booking_review from public, anon, authenticated;
grant select, insert (trip_id, source, source_record_id, picked), update (picked, reviewed_at)
    on public.booking_review to authenticated;
create policy own_reviews on public.booking_review for all to authenticated
    using (user_id = (select auth.uid()))
    with check (user_id = (select auth.uid()) and exists (
        select 1 from public.trip_memory t where t.id = trip_id and t.user_id = (select auth.uid())
    ));

-- 사용자당 첫 완료 시각을 유지한다. 행이 없으면 아직 완료하지 않은 사용자다.
create table public.user_onboarding (
    user_id uuid primary key default auth.uid() references auth.users(id) on delete cascade,
    onboarding_done boolean not null default true check (onboarding_done),
    completed_at timestamptz not null default now()
);
alter table public.user_onboarding enable row level security;
revoke all on public.user_onboarding from public, anon, authenticated;
grant select, insert (onboarding_done) on public.user_onboarding to authenticated;
create policy own_onboarding on public.user_onboarding for select to authenticated
    using (user_id = (select auth.uid()));
create policy finish_onboarding on public.user_onboarding for insert to authenticated
    with check (user_id = (select auth.uid()));

-- 선택 화면의 여행과 새로 만든 여행 모두에서 제외를 유지한다. 한쪽만 저장되면 전체를 취소한다.
create function public.create_reviewed_trip(p_previous uuid, p_memory jsonb, p_reviews jsonb)
returns setof public.trip_memory
language plpgsql security invoker set search_path = '' as $$
declare
    created public.trip_memory;
begin
    if p_previous is not null and not exists (
        select 1 from public.trip_memory where id = p_previous and user_id = auth.uid()
    ) then
        raise insufficient_privilege;
    end if;
    insert into public.trip_memory (scenario_id, memory) values ('custom', p_memory)
        returning * into created;
    insert into public.booking_review (trip_id, source, source_record_id, picked)
        select t.id, r.source, r.source_record_id, r.picked
        from (values (created.id), (p_previous)) t(id)
        cross join jsonb_to_recordset(p_reviews) as r(source text, source_record_id text, picked boolean)
        where t.id is not null
        on conflict (user_id, trip_id, source, source_record_id) do update
            set picked = excluded.picked, reviewed_at = now()
            where booking_review.picked is distinct from excluded.picked;
    return next created;
end $$;
revoke execute on function public.create_reviewed_trip(uuid, jsonb, jsonb) from public, anon;
grant execute on function public.create_reviewed_trip(uuid, jsonb, jsonb) to authenticated;
