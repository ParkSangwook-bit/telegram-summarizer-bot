#Requires -Version 7
# 모델을 어디에 얼마나 썼는지 본다. 로그에 남긴 토큰 수만 읽고, 대화 내용은 읽지 않는다. v1.19.0부터 기록됨. 구글 검색 요금은 넣지 않음.
param([int]$Days = 7, [string]$Region = "ap-northeast-2", [string]$Stack = "summarizer-bot-stack")
$ErrorActionPreference = "Stop"
$env:Path = "C:\Program Files\Amazon\AWSCLIV2;$env:Path"
$price = @{ "gemini-3.8-flash" = 1.5, 0.15, 7.5; "gemini-3.5-flash-lite" = 0.3, 0.03, 2.5 }  # 100만 토큰에 몇 달러 (읽기, 캐시 읽기, 쓰기). 2027-01-01 기준
$name = @{ talk = "불러서 답하기"; "talk-join" = "먼저 답하기"; "talk-judge" = "끼어들지 고르기"; "talk-search" = "검색"; "talk-job" = "정기 작업"; memory = "기억 적기"; diary = "방 일기"; summary = "요약"; photo = "사진 읽기"; voice = "음성 읽기"; video = "영상 읽기" }

$groups = @("SummarizerFunction", "MediaWorkerFunction") | ForEach-Object { "/aws/lambda/" + (aws cloudformation describe-stack-resource --region $Region --stack-name $Stack --logical-resource-id $_ --query "StackResourceDetail.PhysicalResourceId" --output text) }
$query = 'filter @message like /^Model Usage/ | parse @message /Model Usage \[(?<job>[^\]]+)\] model=(?<model>\S+) in=(?<i>\d+) cached=(?<c>\d+) out=(?<o>\d+)/ | stats count(*) as n, sum(i) as tin, sum(c) as tcached, sum(o) as tout by job, model'
$now = [DateTimeOffset]::UtcNow
$id = aws logs start-query --region $Region --log-group-names $groups --start-time $now.AddDays(-$Days).ToUnixTimeSeconds() --end-time $now.ToUnixTimeSeconds() --query-string $query --query queryId --output text
if ($LASTEXITCODE -ne 0) { Write-Host "❌ 로그를 읽지 못했습니다."; exit 1 }
do { Start-Sleep 1; $found = aws logs get-query-results --region $Region --query-id $id | ConvertFrom-Json } while ($found.status -in "Running", "Scheduled")
if ($found.status -ne "Complete") { Write-Host "❌ 로그를 읽지 못했습니다. ($($found.status))"; exit 1 }

$sum = 0.0
$rows = foreach ($r in $found.results) {
    $v = @{}; $r | ForEach-Object { $v[$_.field] = $_.value }
    $p = $price[$v.model]
    $cost = if ($p) { (([double]$v.tin - [double]$v.tcached) * $p[0] + [double]$v.tcached * $p[1] + [double]$v.tout * $p[2]) / 1e6 } else { $null }
    $sum += $cost
    [pscustomobject]@{ "하는 일" = $name[$v.job] ?? $v.job; "모델" = $v.model; "횟수" = [int]$v.n; "읽은 토큰" = [long]$v.tin; "그중 캐시" = [long]$v.tcached; "쓴 토큰" = [long]$v.tout; "달러" = if ($p) { [math]::Round($cost, 3) } else { "단가 모름" } }
}
if (-not $rows) { Write-Host "최근 ${Days}일 동안 기록이 없습니다."; exit 0 }
$rows | Sort-Object "달러" -Descending | Format-Table -AutoSize
Write-Host ("모두 {0:N2}달러 (최근 {1}일)" -f $sum, $Days)
