// reroute/types.py와 실행기(runner.py)가 남기는 기록 형식을 그대로 옮긴 타입. 형식이 바뀌면 여기만 고친다.

export type DecisionKind =
  | 'intervene' | 'hold' | 'silent_duplicate' | 'silent_no_impact'
  | 'resume_silent' | 'resume_resolved' | 'correct' | 'apply_approved' | 'record_rejection'
  | 'extract_fact' | 'ignore_private' | 'ignore_sensitive' | 'clue_only_unverified' | 'not_followed'
  | 'change_confirmed' | 'change_proposed'
export type Mode = 'replay' | 'live' | 'cached'
export type ItemStatus = 'booked' | 'at_risk' | 'rescheduled' | 'cancelled' | 'unresolved'
export type ProposalStatus = 'pending_approval' | 'approved' | 'rejected' | 'expired' | 'withdrawn'
export type VendorStatus = 'not_requested' | 'waiting' | 'confirmed' | 'declined' | 'timeout'
export type DraftKind = 'schedule_diff' | 'vendor_request' | 'late_notice' | 'hotel_notice' | 'flight_change_request' | 'appointment_change'

/** 시각은 모두 시간대가 붙은 ISO 문자열 (예: 2027-05-24T20:30:00+09:00) */
export type IsoTime = string

export interface Citation { source_record_id: string; quote: string }

/** 동행 채널 대화에서 읽은 일정 변화(#119, Decision.schedule_change). 반영은 확인 카드(#33)를 거친다 */
export interface ScheduleChange {
  change: 'new' | 'changed' | 'cancelled' | 'none'
  status: 'confirmed' | 'proposed' | 'clue'
  item_id: string | null
  item: string
  before: IsoTime | null
  after: IsoTime | null
  who: string | null
  why: string | null  // 바뀐 사유. 정해 둔 말로만(아파서·병원에 가야 해서)
  quote?: string  // 감지에 쓴 짧은 발췌. 감지 목록·CLI 출력에는 없음
}

/** runs/<id>.jsonl 한 줄 (RunLogLine) */
export interface RunLogLine {
  scenario_id: string
  event_id: string
  mode: Mode
  decision: DecisionKind
  reason: string
  at_risk: string[]
  proposal_status: ProposalStatus | null
  tool_calls: string[]
  llm_calls: number
  citations: Citation[]
  ts: IsoTime
}

/** Event: 입력 데이터라 정해지지 않은 필드도 그대로 들어온다 */
export interface TripEvent {
  event_id: string
  source: 'email' | 'sms' | 'user' | 'vendor_reply' | 'slack' | 'kac' | 'weather'
  source_record_id: string
  sender_verified?: boolean
  trip_id: string
  type: string
  flight?: string | null
  departure_airport?: string | null
  before?: IsoTime | null
  after?: IsoTime | null
  tz: string
  occurred_at: IsoTime
  body?: string
  // 사용자 이벤트
  proposal_ref?: string
  field?: string
  value?: unknown
  reason?: string
  chosen_instead?: string | null
  // 업체 회신
  item?: string
}

export interface Item {
  outdoor?: boolean
  id: string
  type: string
  status: ItemStatus
  revision?: number
  name?: string
  flight?: string
  location?: string | null
  arrive?: IsoTime
  pickup_at?: IsoTime
  closes?: string
  at?: IsoTime
  checkin_until?: IsoTime
  demo_request_id?: string
  vendor_status?: VendorStatus
  reply_deadline?: IsoTime
  home_card?: string
  added_by?: string // 사용자가 넣은 일정
  chat_edited?: boolean // 화면에서만 붙인다: 시각을 바꾸거나 추가하거나 지운 일정(ServerTrip.schedule_log)
  schedule_change?: '장소 변경' | '시간 변경' | '장소·시간 변경'
  place_coords?: { latitude: number; longitude: number } | null
  place_id?: string // 추천이나 검색에서 고른 곳. KAKAO-로 시작하면 카카오 장소 ID, KAKAO-ADDR-는 주소로 찾은 곳
  place_query?: string // 직접 찾은 장소를 찾은 말
  place_category?: PlaceCategory // 넣을 때 고른 종류나 추천받은 종류
  kakao?: { name: string; location: string } // 카카오가 준 이름·주소. 저장하지 않고 여행을 열 때마다 다시 찾는다
}

export interface Proposal { source_event_id?: string; proposal_id: string; alternative_id: string; status: ProposalStatus }

export interface Impact { at_risk: string[]; calc_steps: string[]; new_times: Record<string, IsoTime>; unconfirmed?: string[] }
export interface WeatherAdvice {
  // S25 등 기존 녹화에는 기상별 판정 필드가 없다.
  suggested_wind_ms?: number | null
  suggested_gust_ms?: number | null
  hazards?: string[]
  severity?: 'high' | 'caution'
  restrict_travel?: boolean
  evidence?: string[]
  provider?: string
  item_id: string
  name: string
  area: string
  start: IsoTime
  end: IsoTime
  peak_pct: number
  suggested_start: IsoTime | null
  suggested_pct: number | null
  source_record_id: string
  issued_at: IsoTime
  comparisons: string[]
}

/** B 트랙 새 옵션(#105). 기록에 없으면 기본값: preferred_transport 'any', notify_by 'app', allow_flight_change true */
export interface TravelerOptions { preferred_transport?: string; notify_by?: string; allow_flight_change?: boolean }

/** 예약 준비용 조회 정보. 승인·발권 권한은 없다. */
export interface FlightBookingCard {
  flight: string
  airline: string
  origin: string
  destination: string
  depart: IsoTime
  airport_arrive: IsoTime
  passengers: number
  checked_bag: boolean | null
  seat_preference: string | null
  seats_left: number
  extra_cost: number
  search: { name: string; url: string } | null
  demo: boolean
}

/** kind가 없으면 'ground'(기존 이동 수단). 'flight'는 대체 항공편(#105) */
export interface Alternative {
  id: string
  name?: string // 실제로 조회한 이동편(Gmail 여행)의 이름과 소요 시간. 없으면 예제 값을 쓴다
  travel_min?: number
  cost: number | null // null이면 요금 미확인
  transfers: number
  arrive: IsoTime // 숙소 도착 예상. 항공편은 공항에서 택시 직행 기준.
  pass: boolean
  reason: string
  kind?: 'ground' | 'flight'
  flight?: string
  depart?: IsoTime
  airport_arrive?: IsoTime // 대체 항공편의 공항 도착
  kept?: string[]
  at_risk?: string[]
  unconfirmed?: string[]
  booking_card?: FlightBookingCard
}

export interface Draft { kind: DraftKind; text: string; citations: Citation[]; needs_vendor_confirmation: boolean }

export interface DelayImpact { at_risk: string[]; unconfirmed: string[]; maybe?: string[] }

export interface Snapshot {
  approved_ride?: {
    proposal_id: string; alternative_id: string; flight_id: string; hotel_id: string
    airport_arrive: IsoTime; depart: IsoTime; arrive: IsoTime; cost: number; transfers: number
    pickup: Record<string, IsoTime>; meeting_ids: string[]; name?: string
  }
  delay_impact?: DelayImpact
  proposals: Proposal[]
  items: Item[]
  notified: { event_id: string; revision: number | null }[]
}

/** reroute/api.py의 trip.chat 한 줄과 확인 카드. 카드의 명령은 서버가 실행하므로 화면은 종류만 본다 */
export interface HotelCheckin {
  deadline: IsoTime | null
  estimated_arrival: IsoTime | null
  inquiry: string
}
export interface ChatCard {
  card_id: string
  reject_card_id?: string
  travel_options?: { name: string; cost: number; arrive: IsoTime; reason: string; recommended: boolean }[]
  text: string
  buttons: string[]
  choices?: string[]
  action: { type: string; index?: number | null; over_budget?: boolean }
  travel?: {
    cost: number
    arrive: IsoTime
    kept: string[] | null
    deadline: IsoTime | null
    destination: string | null
  }
  hotel_checkin?: HotelCheckin
}
export interface ChatMessage {
  id?: string
  historical_card?: boolean
  role: 'user' | 'assistant'
  text: string
  at: IsoTime
  card?: ChatCard | null
  citations?: (Citation & { label: string })[] | null
  booking_card?: FlightBookingCard | null
  /** 루티가 복합 요청에서 실제로 한 일 한 줄(코드가 만든 이름표, #317) */
  did?: string
}

/** reroute/api.py _trip(): 지금 상태, 처리한 이벤트들, 대화 기록 */
export interface ServerStep { personalized?: Step['personalized']; after_event: string; decision: DecisionKind; reason: string; llm_calls: number; shown: Step['shown']; event?: TripEvent }
/** 야외 일정에 대해 루티가 고른 대응 하나. 적용은 확인 카드(card_id)로 승인할 때만 한다 */
export interface WeatherPick {
  card_id: string
  kind: 'time' | 'place' | 'skip' | 'keep'
  title: string
  reasons: string[]
  warnings: string[]
  place: { name: string; url: string } | null
  selection: 'agent' | 'rule' | 'safety'
  expires_at: string
  can_apply: boolean
  can_retry: boolean
  apply_label: string
}
export interface WeatherRecommend {
  key: string
  status: 'none' | 'needed' | 'pending' | 'ready' | 'dismissed' | 'expired'
  card: WeatherPick | null
}
export interface WeatherPanelStatus {
  trip_key: string
  areas: string[]
  now: string
  watches: {
    item_id: string
    area: string
    status: 'checking' | 'waiting' | 'ok' | 'missing' | 'error'
    checked: string | null
    next_check: string | null
    peak_pct: number | null
    advice: WeatherAdvice | null
    unclear?: boolean // 야외인지 몰라 루티가 물을 일정
    recommend?: WeatherRecommend // 구버전 서버에는 없다
  }[]
  asks?: string[] // 야외인데 지역을 몰라 루티가 물을 일정. 구버전 서버에는 없다
  history: { event_id: string; at: string; reason: string; body: string }[]
}
export interface TaxiEstimate {
  source: 'kakao_mobility'
  traffic_basis?: 'current' | 'forecast'
  flight_arrival?: IsoTime | null
  flight_number?: string | null
  airport: string
  flight_id: string
  destination_id: string
  destination_revision: number
  checked_at: IsoTime
  depart: IsoTime
  arrive: IsoTime
  minutes: number
  taxi: number
  toll: number
  cost: number
}

export interface GmailWatch { status: 'off' | 'active' | 'retry' | 'reconnect' | 'unavailable'; version?: string; until?: number }

/** arrive: 예약한 도착 시각. after: 메일에 적힌 새 도착 시각(확인 전) */
export interface FlightQuestion {
  id: string; flight: string; kind: 'delay' | 'cancelled' | 'unclear'; received: string; arrive: string; after?: string
}

interface GmailFlightNotice {
  flight: string; flight_id?: string; priority?: string; cancelled?: boolean; unclear?: boolean
  user_confirmed?: boolean // 등록 안 된 발신자의 메일을 사용자가 맞다고 확인했다
  before?: string; after?: string; warnings?: Record<string, string>
}

export interface ServerTrip extends Snapshot {
  gmail_monitor?: {
    missing: string[]; watch?: GmailWatch; checking?: boolean; error?: 'reconnect' | 'unavailable'
    notice?: GmailFlightNotice
    notices?: GmailFlightNotice[]
    unverified?: FlightQuestion[] // 등록 안 된 발신자의 변경 메일. 답하기 전에는 일정에 쓰지 않는다
  }
  taxi_airports?: Record<string, string>
  has_place_taxi?: boolean
  vendor_replies?: { item_id: string; name: string; received: string; messages: string[] }[]
  airport_taxi?: TaxiEstimate
  airport_taxi_notice?: string
  label?: string
  expires_at?: string | null
  weather?: WeatherPanelStatus
  response_review?: {
    key: string
    status: 'available' | 'running' | 'ready' | 'hold' | 'retry' | 'dismissed'
    entries: { reason: string; action: string | null }[]
  }
  trip_id?: string
  instance_id?: string
  options?: Partial<UserOptions>
  traveler?: Partial<UserOptions>
  scenario_id: string
  mode: Mode
  tz: string
  steps: ServerStep[]
  preferences_log: { proposal_id: string; reason: string; chosen: string | null }[]
  chat: ChatMessage[]
  schedule_log: { item_id: string; before: IsoTime | null; after: IsoTime | null; before_name?: string; after_name?: string; undo?: boolean }[]
  vendor_requests: { item_id: string; text: string; simulated: boolean; at: IsoTime }[]
}

/** .state.json의 steps[]: 이벤트 하나를 처리한 직후 */
export interface Step extends Snapshot {
  personalized?: { budget: number | null; decide_style: 'pick' | 'compare' } // 고른 취향으로 다시 계산함(#167)
  after_event: string
  event: TripEvent
  shown: { impact: Impact | null; alternatives: Alternative[]; drafts: Draft[]; weather_area?: string; weather_missing?: string[]; weather?: WeatherAdvice[]
    proposal_id?: string | null; why?: { title: string; detail: string } } // 취향과 추천의 관계. 문장은 서버가 만든다
}

export interface StateRecord { scenario_id: string; budget: number | null; initial: Snapshot; steps: Step[] }

/** scripts/export_demo.py가 만드는 목록 */
/** 실행에 쓴 사용자 옵션(#109). export_demo.py가 기본값까지 채워 싣는다 */
export interface UserOptions {
  max_extra_cost: number
  max_transfers: number
  checked_bag: boolean | null
  heavy_luggage: boolean
  must_keep: string[]
  preferred_transport: 'taxi' | 'limousine' | 'public' | 'any'
  notify_by: 'app' | 'email' | 'sms'
  allow_flight_change: boolean
  place_interests?: PlaceCategory[] // 온보딩에서 고른 관심사. 서버 기본값 []·normal·any
  pace?: Pace
  place_budget?: PriceTier | 'any'
}

export type PlaceCategory = 'history' | 'art' | 'cafe' | 'food' | 'activity' | 'shopping' | 'sea' | 'nature'
export type Pace = 'slow' | 'normal' | 'fast'
export type PriceTier = 'low' | 'mid' | 'high'

/** GET /places/recommendations 한 장. travel_assumed면 이동시간은 시연용 가정값 */
export interface PlaceRecommendation {
  id: string
  name: string
  location: string
  category: PlaceCategory
  price_tier: PriceTier | null
  duration_min: number
  travel_min: number | null
  travel_assumed: boolean
  source: string
  opens?: string | null // 방문하는 날의 영업시간(실제 검색일 때만)
  closes?: string | null
  hours_known?: boolean // 실제 검색에서 false면 '영업시간 미확인'. 시연 목록에는 없다
  match: string | null // 맞는 관심사 라벨(예: 카페). 없으면 화면은 아무 말도 하지 않는다
}
/** 추천 목록과 지금 고른 속도·예산(일정 추가 화면에서 바꾼다) */
export interface PlaceTaste { pace: Pace; place_budget: PriceTier | 'any' }
/** 추천이 어떻게 나왔는지. total: 서버가 찾은 곳. 시연 목록은 available(시간·예산에 맞는 곳),
 *  실제 검색(live)은 checked(이동시간·영업시간을 조회해 본 곳). need_area면 기준으로 삼을 일정이 없어 지역을 물어야 한다 */
export interface PlaceInfo {
  total: number; available?: number; checked?: number; live?: boolean; area?: string | null; need_area?: boolean; reason: string | null
}
export interface PlaceRecommendations extends PlaceTaste, PlaceInfo { places: PlaceRecommendation[] }

export interface ScenarioEntry {
  id: string
  scenario_id: string
  title: string
  budget: number | null
  options?: UserOptions
  log: string
  state: string
}

export interface RecordIndex {
  trip: {
    trip_id: string
    tz: string
    max_transfers: number
    alternatives: { id: string; name: string; travel_min: number }[]
  }
  scenarios: ScenarioEntry[]
}

/** 한 시나리오 실행: 목록 항목 + 두 기록 파일 */
export interface Run { entry: ScenarioEntry; record: StateRecord; log: RunLogLine[] }

/** records/bookings.json (#113 reroute/agent/booking_extract.py의 Card). 값은 인용이 원문과 맞은 것만 */
export type BookingKind = 'flight' | 'rental' | 'hotel' | 'ticket' | 'event' | 'other'
export interface BookingValue { value: string; quote: string }
export interface BookingCard {
  id: string
  kind: BookingKind
  title: string
  summary: string
  status: 'sure' | 'check' | 'excluded'
  reason: string | null
  at: IsoTime | null
  deadline: IsoTime | null
  values: Record<string, BookingValue>
  dropped: string[]
  revisions: number
}
export interface BookingRecord { prompt_version: string; trip_id: string; tz: string; cards: BookingCard[] }
