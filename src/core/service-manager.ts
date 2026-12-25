import { Notice, Platform } from 'obsidian';
import SemantixPlugin from '../main';
import { HealthStatus } from '../api/client';
import { getElectronNodeModule, getElectronProcess } from '../utils/node-adapter';
import { t } from '../i18n/helpers';

interface ProcessStream {
    on(event: 'data', listener: (chunk: unknown) => void): unknown;
}

interface ManagedProcess {
    pid?: number;
    stdout: ProcessStream | null;
    stderr: ProcessStream | null;
    on(event: 'close', listener: (code: number | null) => void): unknown;
    on(event: 'error', listener: (err: Error) => void): unknown;
    on(event: string, listener: (...args: unknown[]) => void): unknown;
    kill(signal?: string): boolean;
}

interface PortProbeServer {
    once(event: 'error', listener: (error: unknown) => void): unknown;
    listen(port: number, host: string, listener: () => void): unknown;
    address(): { port: number } | string | null;
    close(callback: (error?: Error) => void): unknown;
}

interface NetModule {
    createServer(): PortProbeServer;
}

interface ChildProcessModule {
    spawn: (command: string, args: string[], options: Record<string, unknown>) => ManagedProcess;
    execFileSync: (file: string, args: string[], options: { shell: false; windowsHide: boolean }) => unknown;
}

function getChildProcess(): ChildProcessModule | null {
    return getElectronNodeModule<ChildProcessModule>('child_process');
}

export class ServiceManager {
    private plugin: SemantixPlugin;
    private process: ManagedProcess | null = null;
    private isStarting: boolean = false;
    private isManualStart: boolean = false;
    private startGeneration = 0;
    private onStatusCallback?: (msg: string, meta?: { isFinal?: boolean; level?: 'info' | 'warn' | 'error'; showNotice?: boolean }) => void;
    private lastStatus = '';

    // 自愈与熔断状态机 (Self-Healing & Circuit Breaker)
    private healAttempts: number = 0;
    private readonly maxHealAttempts: number = 3;
    private healingSuspended: boolean = false;
    private healTimer: number | null = null;
    private startupProbeTimer: number | null = null;
    private userIntentStopped: boolean = false;

    constructor(plugin: SemantixPlugin) {
        this.plugin = plugin;
    }

    /**
     * 注册状态消费者
     */
    public setStatusConsumer(callback: (msg: string, meta?: { isFinal?: boolean; level?: 'info' | 'warn' | 'error'; showNotice?: boolean }) => void) {
        this.onStatusCallback = callback;
    }

    private reportStatus(msg: string, meta: { isFinal?: boolean; level?: 'info' | 'warn' | 'error'; showNotice?: boolean } = {}) {
        this.lastStatus = msg;
        const level = meta.level ?? 'info';
        if (level === 'error') this.plugin.logger?.error('service', msg);
        else if (level === 'warn') this.plugin.logger?.warn('service', msg);
        else this.plugin.logger?.info('service', msg);
        const showNotice = meta.showNotice ?? (this.isManualStart || level === 'error');
        if (this.onStatusCallback) this.onStatusCallback(msg, { ...meta, showNotice });
    }

    public getLastStatus(): string { return this.lastStatus; }

    /**
     * 重置自愈计数器与用户主动停止标记
     */
    public resetHealing() {
        this.healAttempts = 0;
        this.healingSuspended = false;
        this.userIntentStopped = false;
        this.cancelSelfHealing();
    }

    /**
     * 设置用户意图标记 (主动停止则禁止自愈)
     */
    public setUserIntentStopped(stopped: boolean) {
        this.userIntentStopped = stopped;
        if (stopped) {
            this.cancelSelfHealing();
        }
    }

    public isUserStopped(): boolean {
        return this.userIntentStopped;
    }

    private cancelSelfHealing() {
        if (this.healTimer !== null) {
            window.clearTimeout(this.healTimer);
            this.healTimer = null;
        }
    }

    private cancelStartupProbe() {
        if (this.startupProbeTimer !== null) {
            window.clearTimeout(this.startupProbeTimer);
            this.startupProbeTimer = null;
        }
    }

    /**
     * 启动期自适应快探活：避免模型加载耗时 5-20s 时落入 30s 慢心跳盲等。
     */
    private scheduleStartupProbe(generation: number, attempt: number = 0) {
        this.cancelStartupProbe();
        const maxAttempts = 20;
        if (attempt >= maxAttempts || generation !== this.startGeneration || !this.isStarting || this.userIntentStopped) {
            return;
        }
        const delays = [1200, 1500, 2000, 2500, 3000];
        const delay = delays[Math.min(attempt, delays.length - 1)] ?? 3000;
        this.startupProbeTimer = window.setTimeout(() => {
            this.startupProbeTimer = null;
            if (generation !== this.startGeneration || !this.isStarting || this.userIntentStopped) return;
            void this.plugin.checkConnection({ silent: true }).then(() => {
                if (generation === this.startGeneration && this.isStarting && !this.userIntentStopped) {
                    this.scheduleStartupProbe(generation, attempt + 1);
                }
            });
        }, delay);
    }

    /**
     * 触发自愈重启流程 (带指数退避与三振出局熔断保护)
     */
    public triggerSelfHealing(reason: string) {
        if (!Platform.isDesktop) return;
        if (this.userIntentStopped) return;
        if (this.healingSuspended) return;
        const { settings } = this.plugin;
        if (settings.backendMode !== 'local' || !settings.autoStartServer) return;
        if (this.isStarting || this.isRunning()) return;
        if (this.healTimer !== null) return; // 已在等待退避调度中

        // 熔断保护：连续失败达到 3 次，停止自动拉起，避免 CPU 飙升与死循环
        if (this.healAttempts >= this.maxHealAttempts) {
            this.healingSuspended = true;
            this.reportStatus(t('SERVICE_HEALING_SUSPENDED'), { isFinal: true, level: 'error' });
            if (this.plugin.noticeCenter) {
                this.plugin.noticeCenter.show('connection', t('SERVICE_HEALING_SUSPENDED'), {
                    timeoutMs: 6000,
                    dedupeMs: 30000,
                });
            } else {
                new Notice(t('SERVICE_HEALING_SUSPENDED'));
            }
            return;
        }

        this.healAttempts++;

        // 指数退避调度: 1次 3s, 2次 6s, 3次 15s
        const backoffDelay = this.healAttempts === 1 ? 3000 : this.healAttempts === 2 ? 6000 : 15000;
        this.reportStatus(t('SERVICE_HEALING_RETRY', {
            reason,
            seconds: backoffDelay / 1000,
            attempt: this.healAttempts,
            max: this.maxHealAttempts,
        }), { level: 'warn' });

        const generation = this.startGeneration;
        this.healTimer = window.setTimeout(() => {
            void (async () => {
                this.healTimer = null;
                if (this.userIntentStopped || this.isRunning() || this.isStarting) return;

                // 自愈前检查外部是否已恢复或手动拉起服务
                const status = await this.plugin.apiClient.checkFullHealth();
                if (generation !== this.startGeneration || this.userIntentStopped ||
                    this.plugin.settings.backendMode !== 'local' || !this.plugin.settings.autoStartServer) return;
                if (status === HealthStatus.READY) {
                    this.onHealthyStable();
                    this.reportStatus(t('SERVICE_STATUS_READY'), { isFinal: true });
                    void this.plugin.checkConnection({ silent: true });
                    return;
                }
                if (status === HealthStatus.LOADING) {
                    this.reportStatus(t('SERVICE_LOADING_MODELS'));
                    return;
                }
                if (status === HealthStatus.ERROR) {
                    this.reportStatus(this.plugin.apiClient.lastHealthResponse?.message || t('STARTUP_FAILED'), { isFinal: true, level: 'error' });
                    return;
                }

                await this.forceKillAndStart({ isHeal: true });
            })();
        }, backoffDelay);
    }

    /**
     * 外部通知连接恢复稳定，重置熔断计数
     */
    public onHealthyStable() {
        this.isStarting = false;
        this.healAttempts = 0;
        this.healingSuspended = false;
        this.cancelSelfHealing();
        this.cancelStartupProbe();
        this.lastStatus = t('SERVICE_STATUS_READY');
    }

    /**
     * 根据配置启动后端服务
     * @param options.force 是否忽略 autoStartServer 配置强制启动
     */
    public async start(options: { force?: boolean; isHeal?: boolean } = {}) {
        const { force = false, isHeal = false } = options;
        if (!Platform.isDesktop) return;
        
        // 如果进程已在运行，且不是为了修复重启，则直接跳过
        if (this.process && !force) return;
        if (this.isStarting) return;

        // 如果用户主动启动，清除停止标记并重置自愈
        if (!isHeal && force) {
            this.resetHealing();
        }

        // 在真正启动前，重置 UI 层的通知锁定状态
        this.plugin.resetStartupNotice();

        const { settings } = this.plugin;
        if (settings.backendMode !== 'local') return;
        
        // 如果不是强制启动且自启选项没开，则跳过
        if (!settings.autoStartServer && !force) return;

        if (!settings.backendPath || settings.backendPath.trim() === '') {
            if (force) {
                if (typeof this.plugin.notify === 'function') {
                    this.plugin.notify('action', t('SERVICE_MISSING_BACKEND_PATH'), { timeoutMs: 4000 });
                } else {
                    new Notice(t('SERVICE_MISSING_BACKEND_PATH'));
                }
            }
            return;
        }

        this.isStarting = true;
        this.isManualStart = Boolean(force && !isHeal);
        const generation = ++this.startGeneration;
        this.plugin.updateAllViewStatus('syncing');

        try {
            // 在真正尝试拉起进程前，无条件检查后端是否已经在外部正常运行（如用户手动启动）
            const status = await this.plugin.apiClient.checkFullHealth();
            if (generation !== this.startGeneration) return;
            if (status === HealthStatus.READY) {
                this.reportStatus(t('SERVICE_ALREADY_RUNNING'), { isFinal: true });
                this.isStarting = false;
                this.onHealthyStable();
                void this.plugin.checkConnection({ silent: !force });
                return;
            }
            if (status === HealthStatus.LOADING) {
                this.reportStatus(t('SERVICE_LOADING_MODELS'));
                this.isStarting = false;
                return;
            }
            if (status === HealthStatus.ERROR) {
                const message = this.plugin.apiClient.lastHealthResponse?.message || t('STARTUP_FAILED');
                this.reportStatus(message, { isFinal: true, level: 'error', showNotice: force });
                if (force) {
                    if (typeof this.plugin.notify === 'function') {
                        this.plugin.notify('connection', message, { timeoutMs: 5000 });
                    } else {
                        new Notice(message);
                    }
                }
                this.isStarting = false;
                return;
            }

            let effectivePort = this.getEffectivePort();
            const net = getElectronNodeModule<NetModule>('net');
            if (net) {
                const probe = (port: number) => new Promise<number>((resolve, reject) => {
                    const server = net.createServer();
                    server.once('error', reject);
                    server.listen(port, '127.0.0.1', () => {
                        const address = server.address();
                        server.close(error => {
                            if (error) reject(error);
                            else resolve(typeof address === 'object' && address ? address.port : port);
                        });
                    });
                });
                try {
                    await probe(effectivePort);
                } catch (error) {
                    if (typeof error !== 'object' || error === null || !('code' in error) || error.code !== 'EADDRINUSE') throw error;
                    effectivePort = await probe(0);
                    settings.backendUrl = `http://127.0.0.1:${effectivePort}`;
                    await this.plugin.saveSettings('local');
                    const portMsg = t('SERVICE_PORT_SWITCHED', { port: effectivePort });
                    this.reportStatus(portMsg, { level: 'warn' });
                    this.plugin.noticeCenter?.show('connection', portMsg, { timeoutMs: 4000 });
                }
            }
            if (generation !== this.startGeneration) return;
            // 构造启动命令
            const fs = getElectronNodeModule<{ existsSync: (path: string) => boolean }>('fs');
            const path = getElectronNodeModule<{ join: (...parts: string[]) => string }>('path');
            const venvPython = path?.join(settings.backendPath, '.venv', Platform.isWin ? 'Scripts' : 'bin', Platform.isWin ? 'python.exe' : 'python');
            const command = settings.pythonPath === 'uv' && venvPython && fs?.existsSync(venvPython)
                ? venvPython : settings.pythonPath;
            const args = command === 'uv'
                ? ['run', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', effectivePort.toString()]
                : ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', effectivePort.toString()];

            const electronProc = getElectronProcess();
            const parentPid = electronProc?.pid ? String(electronProc.pid) : '';
            const env: Record<string, string | undefined> = { 
                ...(electronProc?.env ?? {}), 
                SEMANTIX_PARENT_PID: parentPid,
                SEMANTIX_MODEL_PROFILE: settings.modelProfile || 'auto',
                ...(settings.debugLogging ? { SEMANTIX_LOG_LEVEL: 'DEBUG' } : {}),
            };

            const cp = getChildProcess();
            if (!cp) {
                this.reportStatus(t('SERVICE_UNSUPPORTED_ENV'), { isFinal: true, level: 'error' });
                this.isStarting = false;
                return;
            }

            this.reportStatus(t('STARTUP_WAKING'));
            // 安全：禁用 shell 模式防止 pythonPath 注入攻击
            // spawn 在非 shell 模式下原生支持含空格路径
            const proc = cp.spawn(command, args, {
                cwd: settings.backendPath,
                shell: false,
                windowsHide: true,
                detached: !Platform.isWin,
                env
            });
            this.process = proc;
            let lastStderr = '';

            // 实时监听日志流并写入环形缓冲，便于复制诊断报告
            proc.stdout?.on('data', (chunk: unknown) => {
                if (this.process !== proc) return; // 关键：丢弃非当前活跃进程的日志
                const line = String(chunk);
                this.plugin.logger?.recordEngineOutput('stdout', line);
                if (line.includes("Embedding model loaded") || line.includes("Model loaded")) {
                    this.reportStatus(t('SERVICE_MODEL_LOADED'));
                    window.setTimeout(() => { void this.plugin.checkConnection({ silent: true }); }, 150);
                } else if (line.includes("Uvicorn running on")) {
                    this.reportStatus(t('SERVICE_STATUS_LOADING_MODELS'));
                    // 只有当前进程成功触发时才执行一次健康检查更新
                    window.setTimeout(() => { void this.plugin.checkConnection({ silent: true }); }, 500);
                } else if (line.includes("Downloading")) {
                    this.reportStatus(t('SERVICE_MODEL_DOWNLOADING'), { showNotice: true });
                }
            });

            proc.stderr?.on('data', (chunk: unknown) => {
                if (this.process !== proc) return; 
                const line = String(chunk);
                this.plugin.logger?.recordEngineOutput('stderr', line);
                lastStderr = line.trim().split(/\r?\n/).filter(Boolean).pop() || lastStderr;
                if (line.includes("Embedding model loaded") || line.includes("Model loaded")) {
                    this.reportStatus(t('SERVICE_MODEL_LOADED'));
                    window.setTimeout(() => { void this.plugin.checkConnection({ silent: true }); }, 150);
                }
                if (line.includes("Uvicorn running on")) {
                    this.reportStatus(t('SERVICE_STATUS_LOADING_MODELS'));
                    window.setTimeout(() => { void this.plugin.checkConnection({ silent: true }); }, 500);
                }
                // 识别一些常见的加载提示或错误
                if (line.includes("Loading model") || line.includes("Loading embedding model")) {
                    this.reportStatus(t('SERVICE_LOADING_MODELS'));
                } else if (line.includes("Downloading")) {
                    this.reportStatus(t('SERVICE_MODEL_DOWNLOADING'), { showNotice: true });
                } else if (line.includes("ERROR")) {
                    const firstLine = line.split('\n')[0] ?? '';
                    this.reportStatus(t('SERVICE_START_FAILED', { reason: firstLine.substring(0, 80) }), { level: 'error' });
                }
            });

            proc.on('close', (code) => {
                if (this.process !== proc) return; // 关键：如果是旧进程关闭，不影响状态位和 UI 通知
                
                this.process = null;
                this.isStarting = false;
                this.cancelStartupProbe();
                void this.plugin.checkConnection();
                if (code !== 0 && code !== null) {
                    const reason = `${t('SERVICE_EXITED_ABNORMALLY', { code })}${lastStderr ? ` ${lastStderr.slice(0, 120)}` : ''}`;
                    this.reportStatus(reason, { isFinal: true, level: 'error' });
                    this.triggerSelfHealing(`code ${code}`);
                }
            });

            proc.on('error', (err: Error) => {
                if (this.process !== proc) return;
                this.reportStatus(t('SERVICE_START_FAILED', { reason: err.message }), { isFinal: true, level: 'error' });
                this.process = null;
                this.isStarting = false;
                this.cancelStartupProbe();
                this.triggerSelfHealing(err.message);
            });

            // 启动期自适应快探活，替代单次 3s 探测后落入 30s 盲等
            this.scheduleStartupProbe(generation, 0);

        } catch (error) {
            this.reportStatus(
                t('SERVICE_START_FAILED', { reason: error instanceof Error ? error.message : String(error) }),
                { isFinal: true, level: 'error' }
            );
            this.isStarting = false;
            this.triggerSelfHealing("startup exception");
        }
    }

    /**
     * 从设置项 backendUrl 中动态提取有效端口（默认 8000）
     */
    public getEffectivePort(): number {
        try {
            const parsed = new URL(this.plugin.settings.backendUrl || 'http://127.0.0.1:8000');
            if (parsed.port) return parseInt(parsed.port, 10);
            return parsed.protocol === 'https:' ? 443 : 80;
        } catch {
            return 8000;
        }
    }

    /**
     * 强力清理并重新启动 (支持自愈模式透传)
     */
    public async forceKillAndStart(options: { isHeal?: boolean } = {}) {
        // An explicit restart is a new user intent, even after a previous stop.
        if (!options.isHeal) this.resetHealing();
        const port = this.getEffectivePort();
        this.reportStatus(
            options.isHeal ? t('SERVICE_HEALING_RESTARTING') : t('SERVICE_RESTARTING_PORT', { port })
        );
        this.stop();
        const generation = this.startGeneration;
        // 给系统一点释放资源的时间
        await new Promise(r => window.setTimeout(r, 1000));
        if (generation !== this.startGeneration || this.userIntentStopped) return;
        if (options.isHeal && (this.plugin.settings.backendMode !== 'local' || !this.plugin.settings.autoStartServer)) return;
        await this.start({ force: true, isHeal: options.isHeal });
    }

    /**
     * 停止后端服务并回收资源 (Obsidian 退出或卸载插件时调用)
     */
    public stop() {
        if (!Platform.isDesktop) return;

        // 停止任何正在排队的自愈与启动探活定时器
        this.startGeneration++;
        this.isStarting = false;
        this.isManualStart = false;
        this.cancelSelfHealing();
        this.cancelStartupProbe();

        const targetPid = this.process?.pid;
        if (this.process && targetPid) {
            this.reportStatus(t('SERVICE_STOPPING'), { isFinal: true, showNotice: false });
            this.plugin.noticeCenter?.hideCategory('startup');
            const cp = getChildProcess();
            
            if (Platform.isWin) {
                // Stop the owned process tree synchronously before plugin unload.
                try {
                    if (cp) cp.execFileSync('taskkill', ['/F', '/T', '/PID', String(targetPid)], {
                        shell: false,
                        windowsHide: true
                    });
                } catch {
                    // 忽略进程可能已经自行退出的报错
                }
            } else {
                try {
                    const nodeProcess = getElectronNodeModule<{ kill: (pid: number, signal: string) => void }>('process');
                    if (!nodeProcess) throw new Error('Node process module unavailable');
                    nodeProcess.kill(-targetPid, 'SIGTERM');
                } catch {
                    this.process.kill('SIGTERM');
                }
            }
            
            this.process = null;
        }

    }

    public isRunning(): boolean {
        return this.process !== null;
    }

    /**
     * 判断是否正在处理启动流程（已稳定就绪后不再视为 activating，避免心跳期 UI 抖动）
     */
    public isActivating(): boolean {
        return this.isStarting && Platform.isDesktop;
    }
}

