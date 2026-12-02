<?php
declare(strict_types=1);

function nextPlanValidDate($value): bool {
    if (!is_string($value) || !preg_match('/^\d{4}-\d{2}-\d{2}$/D', $value)) return false;
    $date = DateTimeImmutable::createFromFormat('!Y-m-d', $value);
    return $date !== false && $date->format('Y-m-d') === $value;
}

function nextPlanRead(string $path, string $target): array {
    if (filesize($path) > 1048576) throw new RuntimeException('計畫紀錄過大。');
    $plan = json_decode((string)file_get_contents($path), true, 128, JSON_THROW_ON_ERROR);
    if (!is_array($plan) || ($plan['schema_version'] ?? null) !== 1
        || ($plan['kind'] ?? '') !== 'next_session_plan' || ($plan['target_date'] ?? '') !== $target
        || !nextPlanValidDate($plan['source_date'] ?? null) || $plan['source_date'] >= $target
        || substr($plan['source_date'], 0, 4) !== '2026'
        || ($plan['account_mode'] ?? '') !== 'annual_reset_next_open'
        || !preg_match('/^[a-f0-9]{64}$/D', $plan['model_sha256'] ?? '')
        || !in_array($plan['record_type'] ?? '', ['published_before_open', 'historical_reconstruction'], true)
        || !is_array($plan['rows'] ?? null) || count($plan['rows']) !== 30) {
        throw new RuntimeException('計畫紀錄格式不完整。');
    }
    $finite = static function($value): bool { return (is_int($value) || is_float($value)) && is_finite((float)$value); };
    foreach (['reference_equity', 'cash_before', 'estimated_equity', 'estimated_cash', 'estimated_cash_weight', 'estimated_fees'] as $key) {
        if (!$finite($plan['summary'][$key] ?? null) || $plan['summary'][$key] < 0) throw new RuntimeException('計畫摘要數值不完整。');
    }
    if ($plan['summary']['estimated_equity'] <= 0) throw new RuntimeException('預估總資產無效。');
    $weight = (float)$plan['summary']['estimated_cash_weight'];
    $stocks = [];
    $marketValue = 0.0;
    foreach ($plan['rows'] as $row) {
        if (!is_array($row) || !preg_match('/^[A-Z]{1,5}$/D', $row['stock'] ?? '') || isset($stocks[$row['stock']])) throw new RuntimeException('股票紀錄重複或無效。');
        $stocks[$row['stock']] = true;
        foreach (['model_action', 'reference_price', 'estimated_weight', 'estimated_market_value', 'estimated_fee'] as $key) {
            if (!$finite($row[$key] ?? null)) throw new RuntimeException('股票數值不完整。');
        }
        foreach (['requested_units', 'model_requested_units', 'estimated_units', 'holdings_before', 'estimated_holdings'] as $key) {
            if (!is_int($row[$key] ?? null)) throw new RuntimeException('股票股數不完整。');
        }
        if ($row['reference_price'] <= 0 || abs($row['model_action']) > 1.000001
            || $row['estimated_weight'] < 0 || $row['estimated_market_value'] < 0 || $row['estimated_holdings'] < 0
            || $row['holdings_before'] + $row['estimated_units'] !== $row['estimated_holdings']
            || !in_array($row['estimate_reason'] ?? '', ['hold', 'estimated', 'insufficient_cash', 'partial_insufficient_cash', 'no_position', 'partial_no_position'], true)) {
            throw new RuntimeException('股票預估內容不一致。');
        }
        $weight += $row['estimated_weight'];
        $marketValue += $row['estimated_market_value'];
    }
    if (abs($weight - 1) > 1e-7 || abs(($marketValue + $plan['summary']['estimated_cash']) / $plan['summary']['estimated_equity'] - 1) > 1e-7) {
        throw new RuntimeException('配置合計未通過核對。');
    }
    foreach (['source_close_utc', 'target_open_utc', 'generated_at_utc'] as $key) {
        if (!is_string($plan[$key] ?? null) || !preg_match('/(?:Z|\+00:00)$/D', $plan[$key])) throw new RuntimeException('計畫時間缺少時區。');
        new DateTimeImmutable($plan[$key]);
    }
    if (!is_array($plan['buy_candidates'] ?? null)) throw new RuntimeException('買入候選不完整。');
    foreach ($plan['buy_candidates'] as $stock) if (!is_string($stock) || !isset($stocks[$stock])) throw new RuntimeException('候選股票不合法。');
    $now = new DateTimeImmutable('now', new DateTimeZone('UTC'));
    $plan['execution_state'] = $now < new DateTimeImmutable($plan['target_open_utc']) ? 'before_open' : 'session_started';
    return $plan;
}

function nextPlanHandle(array $query, string $directory): array {
    $action = $query['action'] ?? 'get';
    if (!is_string($action) || !in_array($action, ['get', 'latest'], true)) return [400, ['error' => '查詢功能不正確。']];
    $target = $query['date'] ?? '';
    if ($action === 'get') {
        if (!nextPlanValidDate($target)) return [400, ['error' => '請選擇有效的預計交易日。']];
        if (substr($target, 0, 4) !== '2026') return [200, ['status' => 'unsupported', 'message' => '下一交易日計畫目前提供 2026 年。2021～2025 的原歷史投資組合可切換回「已完成投資組合」查看。']];
    }
    if (!is_dir($directory)) return [200, ['status' => 'not_ready', 'message' => '尚未建立下一交易日計畫，請先完成計畫更新工具設定。']];
    if ($action === 'latest') {
        $dates = [];
        foreach (glob($directory . '/plan_2026-??-??.json') ?: [] as $file) {
            if (preg_match('/^plan_(2026-\d{2}-\d{2})\.json$/D', basename($file), $m) && nextPlanValidDate($m[1])) $dates[] = $m[1];
        }
        if (!$dates) return [200, ['status' => 'not_ready', 'message' => '目前沒有已發布的 2026 年計畫。']];
        sort($dates, SORT_STRING);
        $target = $dates[count($dates) - 1];
    }
    $path = $directory . '/plan_' . $target . '.json';
    if (!is_file($path)) return [200, ['status' => 'missing', 'target_date' => $target, 'message' => '尚未發布此交易日的計畫。可查看最新已發布計畫，或切換已完成投資組合。']];
    try { return [200, nextPlanRead($path, $target)]; }
    catch (Throwable $error) {
        error_log('AWFT next plan: ' . get_class($error));
        return [422, ['error' => '計畫紀錄未通過核對，請重新執行計畫更新工具並保留更新記錄。']];
    }
}

if (!defined('NEXT_PLAN_LIBRARY_ONLY')) {
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    if (($_SERVER['REQUEST_METHOD'] ?? 'GET') !== 'GET') {
        $status = 405; $data = ['error' => '請使用 GET 查詢計畫。'];
    } else {
        [$status, $data] = nextPlanHandle($_GET, __DIR__ . '/awft_next_plans');
    }
    http_response_code($status);
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
}
