<?php
/** Fixed loopback proxy. The browser never receives the model-service token. */
declare(strict_types=1);

function modelSimulationDate($value): string {
    if (!is_string($value) || !preg_match('/^\d{4}-\d{2}-\d{2}$/D', $value)) {
        throw new InvalidArgumentException('日期須為 YYYY-MM-DD。');
    }
    $date = DateTimeImmutable::createFromFormat('!Y-m-d', $value);
    if (!$date || $date->format('Y-m-d') !== $value) {
        throw new InvalidArgumentException('日期不合法。');
    }
    return $value;
}

function modelSimulationTransport(string $method, string $path, ?array $payload, array $config): array {
    $token = $config['token'] ?? '';
    $port = $config['port'] ?? 8765;
    if (!is_string($token) || !preg_match('/^[0-9a-f]{64}$/D', $token) || !is_int($port) || $port < 1024 || $port > 65535) {
        return [503, ['error' => '模型連線設定尚未完成，請先執行 CONNECT_WEBSITE.bat。']];
    }
    // Neither host nor route can be supplied by the HTTP client.
    $url = 'http://127.0.0.1:' . $port . $path;
    $headers = ['Accept: application/json', 'X-Model-Token: ' . $token, 'Content-Type: application/json'];
    $encoded = $payload === null ? null : json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
    $status = 0;
    if (function_exists('curl_init')) {
        $curl = curl_init($url);
        curl_setopt_array($curl, [CURLOPT_RETURNTRANSFER => true, CURLOPT_HTTPHEADER => $headers,
            CURLOPT_CONNECTTIMEOUT => 3, CURLOPT_TIMEOUT => 120, CURLOPT_FOLLOWLOCATION => false,
            CURLOPT_PROXY => '', CURLOPT_CUSTOMREQUEST => $method]);
        if ($encoded !== null) curl_setopt($curl, CURLOPT_POSTFIELDS, $encoded);
        $body = curl_exec($curl);
        $status = (int)curl_getinfo($curl, CURLINFO_RESPONSE_CODE);
        curl_close($curl);
    } else {
        $options = ['method' => $method, 'header' => implode("\r\n", $headers), 'timeout' => 120,
            'ignore_errors' => true, 'follow_location' => 0];
        if ($encoded !== null) $options['content'] = $encoded;
        $context = stream_context_create(['http' => $options]);
        $body = @file_get_contents($url, false, $context);
        foreach (($http_response_header ?? []) as $header) {
            if (preg_match('/^HTTP\/\S+\s+(\d{3})\b/', $header, $matches)) $status = (int)$matches[1];
        }
    }
    if ($body === false || !$status) {
        return [503, ['error' => '模型服務尚未連線。請開啟 START_MODEL_SERVICE.bat，看到「模型服務已啟動」後再重新連線。']];
    }
    $data = json_decode($body, true);
    if (!is_array($data)) return [502, ['error' => '模型服務回傳格式不完整，請重新啟動模型服務。']];
    if ($status < 200 || $status >= 300) {
        return [in_array($status, [400, 403, 404, 409, 413, 415, 422, 503], true) ? $status : 502,
            ['error' => is_string($data['error'] ?? null) ? $data['error'] : '模型計算未完成。']];
    }
    return [200, $data];
}

function modelSimulationHandle(string $method, array $query, string $input, array $config, ?callable $transport = null): array {
    $transport = $transport ?? 'modelSimulationTransport';
    try {
        $action = $query['action'] ?? 'metadata';
        if (!is_string($action) || !in_array($action, ['metadata', 'run', 'stock'], true)) return [400, ['error' => '查詢功能不正確。']];
        if ($action === 'metadata') {
            if ($method !== 'GET') return [405, ['error' => '請使用 GET 查詢資料範圍。']];
            return $transport('GET', '/metadata', null, $config);
        }
        if ($action === 'stock') {
            if ($method !== 'GET') return [405, ['error' => '請使用 GET 查詢個股。']];
            $stock = $query['stock'] ?? null;
            if (!is_string($stock) || !preg_match('/^[A-Z]{1,5}$/D', $stock)) throw new InvalidArgumentException('股票代號不合法。');
            $start = modelSimulationDate($query['start'] ?? null);
            $end = modelSimulationDate($query['end'] ?? null);
            if ($start > $end) throw new InvalidArgumentException('開始日期不能晚於結束日期。');
            return $transport('GET', '/stock?' . http_build_query(['stock' => $stock, 'start' => $start, 'end' => $end], '', '&', PHP_QUERY_RFC3986), null, $config);
        }
        if ($method !== 'POST') return [405, ['error' => '請使用 POST 執行模擬。']];
        if (strlen($input) > 4096) return [413, ['error' => '模擬設定過長。']];
        $settings = json_decode($input, true);
        if (!is_array($settings) || json_last_error() !== JSON_ERROR_NONE) return [400, ['error' => '模擬設定格式錯誤。']];
        if (array_diff(array_keys($settings), ['cash', 'start', 'end', 'country', 'model'])) return [400, ['error' => '模擬設定含不支援的參數。']];
        if (($settings['country'] ?? 'us') !== 'us' || ($settings['model'] ?? 'reinforce') !== 'reinforce') throw new InvalidArgumentException('目前僅提供美股 AWFT 模型。');
        $cash = $settings['cash'] ?? null;
        if (!is_string($cash) && !is_int($cash) && !is_float($cash)) throw new InvalidArgumentException('本金格式錯誤。');
        $cash = (string)$cash;
        if (!preg_match('/^\d{1,10}(?:\.\d{1,2})?$/D', $cash) || (float)$cash < 1 || (float)$cash > 1000000000) throw new InvalidArgumentException('本金須為 1 至 1,000,000,000 美元，最多兩位小數。');
        $start = modelSimulationDate($settings['start'] ?? null);
        $end = modelSimulationDate($settings['end'] ?? null);
        if ($start > $end) throw new InvalidArgumentException('開始日期不能晚於結束日期。');
        return $transport('POST', '/simulate', ['cash' => $cash, 'start' => $start, 'end' => $end], $config);
    } catch (InvalidArgumentException $error) {
        return [422, ['error' => $error->getMessage()]];
    } catch (Throwable $error) {
        error_log('Model simulation proxy: ' . get_class($error));
        return [500, ['error' => '模型模擬服務暫時無法使用，請查看伺服器紀錄。']];
    }
}

if (!defined('MODEL_SIMULATION_LIBRARY_ONLY')) {
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    header('X-Content-Type-Options: nosniff');
    $configPath = __DIR__ . '/model_service_config.php';
    if (!is_file($configPath)) {
        $status = 503;
        $result = ['error' => '尚未連接模型。請先執行 CONNECT_WEBSITE.bat 完成網站連接。'];
    } else {
        $config = require $configPath;
        if (!is_array($config)) $config = [];
        $length = (int)($_SERVER['CONTENT_LENGTH'] ?? 0);
        if ($length > 4096) {
            $status = 413;
            $result = ['error' => '模擬設定過長。'];
        } else {
            $input = file_get_contents('php://input', false, null, 0, 4097);
            [$status, $result] = modelSimulationHandle($_SERVER['REQUEST_METHOD'] ?? 'GET', $_GET, $input === false ? '' : $input, $config);
        }
    }
    http_response_code($status);
    echo json_encode($result, JSON_UNESCAPED_UNICODE | JSON_INVALID_UTF8_SUBSTITUTE);
}
