#!/usr/bin/env bash
# 每条断言按整行统计，脚本崩溃和零断言也计作失败。
set -u
cd "$(dirname "$0")/.." || exit 1
echo "TAP version 13"
total=0
fail=0
for suite in test_cli test_isolation test_cgroup test_errors test_concurrency test_duplicate; do
    output=$(bash "tests/$suite.sh" 2>&1)
    rc=$?
    before=$total
    old=$fail
    while IFS= read -r line; do
        case "$line" in
            "ok - "*) ((total+=1)); echo "ok $total - ${line#ok - }" ;;
            "not ok - "*) ((total+=1)); ((fail+=1)); echo "not ok $total - ${line#not ok - }" ;;
            *) echo "# $line" ;;
        esac
    done <<< "$output"
    if (( total == before || (rc != 0 && old == fail) )); then
        ((total+=1))
        ((fail+=1))
        echo "not ok $total - $suite 缺少断言或异常退出 (rc=$rc)"
    fi
done
echo "1..$total"
echo "# $fail failed / $total"
((total > 0 && fail == 0))
