// 목적지는 확인창을 여는 단서일 뿐이다. 저장할 여행 ID는 사용자가 직접 정한다.
const places = ['제주', '부산', '서울', '강릉', '여수', '경주', '일본', '도쿄', '오사카', '후쿠오카', '교토',
  '삿포로', '오키나와', '대만', '홍콩', '태국', '베트남', '유럽', '미국', '프랑스', '파리', '런던']

export function otherTopic(text: string, current: string, labels: string[]) {
  const names = labels.map(label => label.split(' · ')[0].replace(/\s*여행$/, '').trim()).filter(name => name.length > 1)
  const found = [...names, ...places].find(name => text.includes(name) && !current.includes(name))
  if (found) return found + ' 여행'
  if (/(?:다른|다음|새로운|새)\s*여행/.test(text)) return '새 여행'
  const topic = text.match(/(?:^|\s)([가-힣a-zA-Z]{2,12})\s*여행/)?.[1]
  return topic && !current.includes(topic) && !['이번', '지금', '우리', '여기', '나의', '오늘'].includes(topic)
    ? topic + ' 여행' : ''
}
