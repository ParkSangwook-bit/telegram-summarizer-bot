#Requires -Version 7
# 대화 봇 연결: 토큰을 화면에 보이지 않게 받아 AWS에 저장하고, 텔레그램이 그 봇의 글을 이 서버로 보내게 한다.
param([string]$Region = "ap-northeast-2", [string]$Stack = "summarizer-bot-stack")
$ErrorActionPreference = "Stop"
$env:Path = "C:\Program Files\Amazon\AWSCLIV2;$env:Path"

$token = (Read-Host "BotFather가 준 대화 봇의 토큰을 붙여 넣고 Enter" -MaskInput).Trim()
$api = "https://api.telegram.org/bot$token"
try { $me = (Invoke-RestMethod "$api/getMe").result } catch { Write-Host "❌ 토큰이 맞지 않습니다. BotFather에서 다시 복사해 주세요."; exit 1 }
Write-Host "✅ $($me.first_name) (@$($me.username))"
if (-not $me.can_read_all_group_messages) { Write-Host "❌ BotFather에서 /setprivacy 를 Disable로 바꾼 뒤 다시 실행해 주세요."; exit 1 }

Write-Host "AWS에 저장하는 중입니다. 1~2분 걸립니다."
$out = aws cloudformation update-stack --region $Region --stack-name $Stack --use-previous-template --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameters `
    "ParameterKey=TelegramTokenParameter,UsePreviousValue=true" "ParameterKey=GeminiApiKeyParameter,UsePreviousValue=true" "ParameterKey=TalkBotTokenParameter,ParameterValue=$token" 2>&1 | Out-String
if ($LASTEXITCODE -eq 0) {
    aws cloudformation wait stack-update-complete --region $Region --stack-name $Stack
    if ($LASTEXITCODE -ne 0) { Write-Host "❌ AWS에 저장하지 못했습니다."; exit 1 }
} elseif ($out -notmatch "No updates are to be performed") { Write-Host "❌ AWS에 저장하지 못했습니다.`n$($out.Replace($token, '***'))"; exit 1 }

$bot = aws cloudformation describe-stacks --region $Region --stack-name $Stack --query "Stacks[0].Outputs[?OutputKey=='SummarizerFunctionApi'].OutputValue" --output text
$hmac = [System.Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($token))
$secret = [Convert]::ToHexString($hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes("telegram-webhook-secret"))).ToLower()
$set = Invoke-RestMethod "$api/setWebhook" -Method Post -Body @{ url = ($bot.Trim() -replace "/bot$", "/talk"); secret_token = $secret; drop_pending_updates = "true"; allowed_updates = '["message","my_chat_member","callback_query","poll"]' }
# 명령 셋은 친 사람과 봇에게만 보이게 함 (is_ephemeral)
$commands = @(
    @{ command = "memory"; description = "이 방의 기억과 내 기억 보기"; is_ephemeral = $true }
    @{ command = "forget"; description = "내 기억을 모두 지우고 더 적지 않기"; is_ephemeral = $true }
    @{ command = "remember"; description = "내 기억을 다시 적기"; is_ephemeral = $true }
)
$null = Invoke-RestMethod "$api/setMyCommands" -Method Post -ContentType "application/json; charset=utf-8" -Body (@{ commands = $commands; scope = @{ type = "all_group_chats" } } | ConvertTo-Json -Depth 4)
if ($set.ok) { Write-Host "✅ 연결했습니다. 이제 요약 봇이 있는 방에 @$($me.username) 을 넣어 주세요." } else { Write-Host "❌ 텔레그램에 연결하지 못했습니다." }
