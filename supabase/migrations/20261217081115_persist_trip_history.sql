-- #199. 여행 한 행에서 일정·대화·여행 설정의 버전을 함께 검사한다.
alter table public.trip_memory
    add column itinerary jsonb check (jsonb_typeof(itinerary) = 'object'),
    add column chat_log jsonb not null default '[]' check (jsonb_typeof(chat_log) = 'array'),
    add column updated_at timestamptz not null default now(),
    add column finished_at timestamptz;
grant insert (itinerary), update (itinerary, chat_log, finished_at) on public.trip_memory to authenticated;
create index trip_expiry on public.trip_memory (finished_at) where finished_at is not null;

-- 종료 요청 시 DB 시각을 쓴다. 같은 요청이 반복돼도 기한이 연장되지 않는다.
create function public.stamp_trip() returns trigger
language plpgsql security invoker set search_path = '' as $$
begin
    new.updated_at := now();
    if old.finished_at is not null then
        -- 종료 후에는 대화 전체 삭제만 허용한다. REST로 직접 갱신해도 같은 규칙을 적용한다.
        if new.finished_at is distinct from old.finished_at
            or new.memory is distinct from old.memory
            or new.itinerary is distinct from old.itinerary
            or new.chat_log <> '[]'::jsonb then
            raise exception 'finished trip is read-only';
        end if;
    elsif new.finished_at is not null then
        new.finished_at := now();
    end if;
    return new;
end $$;
revoke execute on function public.stamp_trip() from public, anon, authenticated;
create trigger stamp_trip_update before update on public.trip_memory
    for each row execute function public.stamp_trip();

-- 만료 직후에는 다음 cron 실행 전에도 사용자에게 보이지 않는다.
create policy trip_not_expired on public.trip_memory as restrictive for all to authenticated
    using (finished_at is null or finished_at > now() - interval '720 hours')
    with check (finished_at is null or finished_at > now() - interval '720 hours');
create policy review_trip_visible on public.booking_review as restrictive for all to authenticated
    using (exists (select 1 from public.trip_memory t where t.id = trip_id and t.user_id = (select auth.uid())));

-- 예약 선택과 최초 일정이 같은 트랜잭션에 저장된다. 기존 #168 함수도 이전 클라이언트용으로 유지한다.
create function public.create_trip_with_history(p_previous uuid, p_memory jsonb, p_reviews jsonb, p_itinerary jsonb)
returns setof public.trip_memory
language plpgsql security invoker set search_path = '' as $$
declare
    created_id uuid;
begin
    select id into strict created_id from public.create_reviewed_trip(p_previous, p_memory, p_reviews);
    return query update public.trip_memory set itinerary = p_itinerary
        where id = created_id and user_id = auth.uid() returning *;
end $$;
revoke execute on function public.create_trip_with_history(uuid, jsonb, jsonb, jsonb) from public, anon;
grant execute on function public.create_trip_with_history(uuid, jsonb, jsonb, jsonb) to authenticated;

-- Supabase Cron 필요. 여행에 딸린 booking_review는 기존 FK의 ON DELETE CASCADE로 지운다.
select cron.schedule('reroute-expire-trips', '* * * * *', $job$
    delete from public.trip_memory
    where finished_at is not null and finished_at <= now() - interval '720 hours'
        and scenario_id <> 'kac-monitor-v1'
$job$);
