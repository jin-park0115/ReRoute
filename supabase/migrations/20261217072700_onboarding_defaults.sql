-- 온보딩 두 화면에서 고른 항목만 허용한다. 기존 여행의 값은 계정으로 복사하지 않는다.
alter table public.travel_preferences
    drop constraint travel_preferences_options_check,
    add constraint travel_preferences_options_check check (
        jsonb_typeof(options) = 'object' and octet_length(options::text) <= 2048
        and options - array['max_extra_cost','decide_style','buffer_min','allow_flight_change',
                            'checked_bag','heavy_luggage','preferred_transport'] = '{}'::jsonb
        and (not options ? 'max_extra_cost' or (jsonb_typeof(options->'max_extra_cost') = 'number'
            and options->>'max_extra_cost' ~ '^[0-9]+$'))
        and (not options ? 'buffer_min' or options->'buffer_min' in ('0','15','30'))
        and (not options ? 'decide_style' or options->'decide_style' in ('"pick"','"compare"'))
        and (not options ? 'allow_flight_change' or jsonb_typeof(options->'allow_flight_change') = 'boolean')
        and (not options ? 'checked_bag' or jsonb_typeof(options->'checked_bag') = 'boolean')
        and (not options ? 'heavy_luggage' or jsonb_typeof(options->'heavy_luggage') = 'boolean')
        and (not options ? 'preferred_transport' or options->'preferred_transport'
            in ('"taxi"','"limousine"','"public"','"any"'))
    );
