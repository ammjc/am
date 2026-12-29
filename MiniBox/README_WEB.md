# 本地控制台

参赛演示建议直接打开 web/lab.html。此静态页面只读本地报告。

若需运行命令，在专用 Ubuntu 测试机中运行 `sudo bash scripts/start_web.sh --no-browser`。把终端显示的完整地址粘贴到本机浏览器。退出用 Ctrl+C。服务默认端口 8080，可追加 --port 9000。

可以依次输入：

```
version
run -d --name show --network none busybox /bin/sleep 120
ps -a
stats --no-stream
inspect show
rm -f show
```

管理接口和终端要求令牌。仅健康检查和静态资源可匿名访问。列表接口省略环境变量，命令审计只保留动词。终端 inspect、日志及服务器启动信息仍可能包含敏感信息。令牌拥有者可能操作宿主资源，务必保持本机访问。详情见 README.md。
