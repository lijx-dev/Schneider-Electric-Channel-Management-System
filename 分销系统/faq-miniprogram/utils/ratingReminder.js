// 销售评分提醒的日期工具（统一按 Asia/Shanghai 判断，不依赖服务器/设备时区）
//
// 实现方式：取时间戳后固定 +8 小时，再用 getUTC* 读取「上海墙上时间」。
// 这样无论设备时区是 UTC、UTC-5 还是别的，判断结果都与上海一致（中国无夏令时）。
//
// 重要限制：工作日只用「周一到周五」近似，
// 无法感知法定节假日与调休（如春节、国庆、周末补班），
// 因此月末遇长假时提醒日期可能与实际工作日不一致，属于已知精度损失，不做假装精确的处理。
const SHANGHAI_OFFSET_MS = 8 * 60 * 60 * 1000;

// 取上海时区下的年月日与星期（0=周日 … 6=周六）；入参非法时返回 null
function getShanghaiParts(input) {
  let time;
  if (input === undefined || input === null) {
    time = Date.now();
  } else if (input instanceof Date) {
    time = input.getTime();
  } else {
    time = new Date(input).getTime();
  }

  if (!Number.isFinite(time)) return null;

  const shifted = new Date(time + SHANGHAI_OFFSET_MS);
  const year = shifted.getUTCFullYear();
  const month = shifted.getUTCMonth() + 1;
  const day = shifted.getUTCDate();

  return {
    year,
    month,
    day,
    weekday: shifted.getUTCDay(),
    dateKey: `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`
  };
}

// 上海时区的日期字符串 yyyy-mm-dd，用于 Storage 去重等场景；入参非法时返回空串
function getShanghaiDateKey(input) {
  const parts = getShanghaiParts(input);
  return parts ? parts.dateKey : '';
}

// 两个时间点是否落在上海时区的同一天
function isSameShanghaiDay(a, b) {
  const left = getShanghaiParts(a);
  const right = getShanghaiParts(b);
  if (!left || !right) return false;
  return left.year === right.year && left.month === right.month && left.day === right.day;
}

function isWeekend(weekday) {
  return weekday === 0 || weekday === 6;
}

// 入参时间点是否落在「所在地当月的最后 N 个工作日」内（工作日按周一至周五近似）
function isInLastWorkdaysOfMonth(input, workdays) {
  const limit = Number(workdays) > 0 ? Number(workdays) : 3;
  const parts = getShanghaiParts(input);
  if (!parts) return false;
  // 周末本身不是工作日，直接排除
  if (isWeekend(parts.weekday)) return false;

  // 当月最后一天的日号：Date.UTC 下「下月第 0 天」即本月最后一天
  const lastDate = new Date(Date.UTC(parts.year, parts.month, 0)).getUTCDate();

  let counted = 0;
  for (let day = lastDate; day >= 1; day -= 1) {
    const weekday = new Date(Date.UTC(parts.year, parts.month - 1, day)).getUTCDay();
    if (isWeekend(weekday)) continue;

    counted += 1;
    if (counted > limit) return false;
    if (day === parts.day) return true;
  }

  return false;
}

module.exports = {
  getShanghaiDateKey,
  isSameShanghaiDay,
  isInLastWorkdaysOfMonth
};
