-- 선택 사항. Supabase에서 pg_cron, pg_net을 활성화하고 Vault에
-- reroute_api_url(끝에 / 없는 HTTPS 주소), reroute_kac_tick(서버 KAC_TICK_TOKEN)을 등록한다.
-- 메일 변화와 무관한 빈 호출을 피하고, 처리할 운항편이 있을 때만 서버를 깨운다.
select cron.schedule('reroute-kac-due', '* * * * *', $job$
    select net.http_post(
        url := (select decrypted_secret from vault.decrypted_secrets where name='reroute_api_url')
               || '/internal/kac/tick',
        headers := jsonb_build_object('Content-Type', 'application/json', 'X-KAC-Token',
                   (select decrypted_secret from vault.decrypted_secrets where name='reroute_kac_tick')),
        body := '{}'::jsonb,
        timeout_milliseconds := 90000
    )
    where exists (
        select 1 from reroute_kac.watch
        where left(id,8) = to_char(now() at time zone 'Asia/Seoul','YYYYMMDD')
          and (value->>'due')::timestamptz <= now()
    );
$job$);
-- 중지할 때 select cron.unschedule('reroute-kac-due');
