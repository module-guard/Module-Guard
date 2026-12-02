# 버전 비교 `counts` 키 규약

`GET /api/repositories/{owner}/{name}/trust/compare` 의 `counts` 는 **비교 전체**(반환된 페이지가 아니라 모든 변경)에서
센 값이다.

## 키

- 모든 키는 정확히 `<kind>:<change>` 이다. 콜론은 **하나**뿐이다.
- `kind` ∈ `resource`, `edge`, `finding`
- `change` ∈ `added`, `removed`, `modified`, `unchanged`, `uncertain`
- 해당 조합의 변경이 없으면 키는 없다(0을 채우지 않는다). 이 밖의 키는 만들어지지 않는다.
- `uncertain`: 두 버전의 분석 조건이 같다고 확인되지 않아 "변경"과 "동일"을 단정하지 않는 경우(특히 `finding`).
  `unchanged` 로 합치거나 지우지 않는다.

## 파싱 규칙

클라이언트는 첫 콜론에서 나눈다(`key.indexOf(":")`). 콜론이 없는 키가 오면 `기타` 로 모으고 그 키 전체를 `change` 로
취급한다. 이 규칙은 서버가 규약 밖의 키를 만들더라도 값을 잃지 않게 하기 위한 것이며, 현재 서버는 규약 밖의 키를
만들지 않는다.

## 이미 나눠 둔 값

`count_items` 는 같은 숫자를 `{kind, change, count}` 로 나눠 담는다(정렬: kind, change). 문자열을 나눌 필요가 없는
클라이언트는 이것을 쓴다. 두 값은 항상 같은 숫자다(테스트가 고정한다).

## 호환

`counts` 는 그대로이고 `count_items` 만 더해졌다(기본값 빈 목록). 기존 소비자는 바꾸지 않아도 된다.
