# systemd 部署（用户级，免 root）

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/gpuctl-{server,agent}.service ~/.config/systemd/user/
# 按需编辑 ExecStart 路径

systemctl --user daemon-reload
systemctl --user enable --now gpuctl-server gpuctl-agent
loginctl enable-linger "$USER"     # 退出登录后仍运行（GPU 机器必做）

journalctl --user -u gpuctl-agent -f   # 查日志
```

agent 也可脱离 server 独立部署（分体拓扑）：只装 agent unit，`agent.yaml` 指向远端 server。
