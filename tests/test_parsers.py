"""procfs/sysfs parsers and the cmdline/unit-file allowlists."""
from stratop.collectors.host import cpu_pct, parse_cpu_line, parse_diskstats, parse_meminfo
from stratop.collectors.procs import parse_stat
from stratop.discovery.engine import parse_ports
from stratop.discovery.sockets import (classify_bind, cmdline_hints, decode_addr, parse_cgroup, parse_proc_net,
                                            probe_host_for, unit_env)
from stratop import fmt

TCP4 = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:2CAA 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 41234 1 0000000000000000 100 0 0 10 0
   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1111 1 0000000000000000 100 0 0 10 0
   2: 0100007F:2CAA 0100007F:D431 01 00000000:00000000 00:00000000 00000000  1000        0 0 1 0000000000000000 20 4 30 10 -1
"""
TCP6 = """  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000000000000000000001000000:04D2 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 5555 1 0000000000000000 100 0 0 10 0
   1: 00000000000000000000000000000000:1F90 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 6666 1 0000000000000000 100 0 0 10 0
"""


def test_proc_net_tcp_ipv4_listen_only():
    rows = parse_proc_net(TCP4, "ipv4")
    assert rows == [("127.0.0.1", 11434, 41234), ("0.0.0.0", 22, 1111)]


def test_proc_net_tcp6():
    rows = parse_proc_net(TCP6, "ipv6")
    assert rows == [("::1", 1234, 5555), ("::", 8080, 6666)]


def test_decode_v4_mapped_and_classify():
    assert decode_addr("0000000000000000FFFF00000100007F", "ipv6") == "::ffff:127.0.0.1"
    assert classify_bind("::ffff:127.0.0.1") == "loopback"
    assert classify_bind("127.0.0.1") == "loopback"
    assert classify_bind("0.0.0.0") == "all"
    assert classify_bind("::") == "all"
    assert classify_bind("192.168.1.5") == "other"
    assert probe_host_for("::ffff:127.0.0.1") == "127.0.0.1"
    assert probe_host_for("0.0.0.0") == "127.0.0.1"
    assert probe_host_for("::") == "::1"


def test_parse_stat_comm_with_spaces_and_parens():
    text = "4242 (llama server (x)) S 1 4242 4242 0 -1 4194560 100 0 0 0 250 50 0 0 20 0 8 0 98765 1000 2048 rest"
    st = parse_stat(text)
    assert st["comm"] == "llama server (x)"
    assert st["ppid"] == 1 and st["ticks"] == 300 and st["start_time"] == 98765 and st["rss_pages"] == 2048
    assert parse_stat("garbage") is None


def test_cpu_line_and_pct():
    a = parse_cpu_line("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3 4\n")
    b = parse_cpu_line("cpu  200 0 200 800 100 0 0 0 0 0\n")
    assert a == (1000, 200) and b == (1300, 400)
    assert round(cpu_pct(a, b), 1) == 66.7
    assert cpu_pct(None, b) is None
    assert cpu_pct(b, a) is None


def test_meminfo():
    used, total = parse_meminfo("MemTotal:  1000 kB\nMemFree: 100 kB\nMemAvailable:  250 kB\n")
    assert total == 1000 * 1024 and used == 750 * 1024
    assert parse_meminfo("MemTotal: 10 kB\n") == (None, 10 * 1024)


def test_diskstats_whole_devices_only():
    text = (" 259       0 nvme0n1 10 0 200 0 5 0 100 0 0 0 0\n"
            " 259       1 nvme0n1p1 10 0 999 0 5 0 999 0 0 0 0\n"
            "   8       0 sda 1 0 8 0 1 0 8 0 0 0 0\n")
    assert parse_diskstats(text, {"nvme0n1", "sda"}) == ((200 + 8) * 512, (100 + 8) * 512)


def test_cgroup_unit_and_container():
    assert parse_cgroup("0::/system.slice/ollama.service\n") == ("ollama.service", None)
    assert parse_cgroup("0::/user.slice/user-1000.slice/session-3.scope\n") == (None, None)
    unit, ctr = parse_cgroup("0::/system.slice/docker-0123456789abcdef0123.scope\n")
    assert unit is None and ctr == "0123456789ab"


def test_cmdline_allowlist_drops_everything_else():
    argv = ["/opt/llama/llama-server", "-m", "/models/secret-dir/Qwen3-8B-Q4_K_M.gguf", "--port", "8081",
            "--host", "127.0.0.1", "--api-key", "sk-SECRET", "--hf-token=hf_SECRET"]
    h = cmdline_hints(argv)
    assert h == {"model": "Qwen3-8B-Q4_K_M", "port": "8081", "host": "127.0.0.1"}
    assert "SECRET" not in repr(h) and "secret-dir" not in repr(h)


def test_cmdline_vllm_serve_and_equals_form():
    assert cmdline_hints(["vllm", "serve", "Qwen/Qwen3-8B", "--port=8000"]) == {"model": "Qwen/Qwen3-8B", "port": "8000"}
    assert cmdline_hints([]) == {}


def test_unit_env_allowlist(tmp_path):
    (tmp_path / "ollama.service").write_text(
        '[Service]\nEnvironment="OLLAMA_HOST=0.0.0.0:11434" "HF_TOKEN=hf_SECRET"\nEnvironment=OLLAMA_MODELS=/srv\n')
    d = tmp_path / "ollama.service.d"
    d.mkdir()
    (d / "override.conf").write_text("[Service]\nEnvironment=OLLAMA_HOST=127.0.0.1:11500 API_KEY=x\n")
    env = unit_env("ollama.service", roots=(str(tmp_path),))
    assert env == {"OLLAMA_HOST": "127.0.0.1:11500"}
    assert unit_env(None) == {}


def test_parse_ports():
    assert parse_ports("1234,8000-8002") == {1234, 8000, 8001, 8002}
    assert parse_ports(None) is None
    for bad in ("0", "70000", "9000-8000", "1-9000"):
        try:
            parse_ports(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_clean_strips_terminal_escapes():
    s = fmt.clean("qwen\x1b[31mRED\x1b]0;title\x07\x00 ok" + "x" * 500, 40)
    assert "\x1b" not in s and "\x00" not in s and "\x07" not in s
    assert len(s) <= 40


def test_units():
    assert fmt.gib(38.5 * 2**30) == "38.500"
    assert fmt.ctx_short(262144) == "256K"
    assert fmt.pct(None) == "N/A"
