const app = getApp();
const env = require('../../config/env');
const {
  buildWeeklyQuizSeenKey,
  shouldShowWeeklyQuizBadge
} = require('./weeklyQuizBadge');
const {
  getShanghaiDateKey,
  isSameShanghaiDay,
  isInLastWorkdaysOfMonth
} = require('../../utils/ratingReminder');

function stripCompanySuffix(name) {
  if (!name) {
    return '';
  }

  return String(name)
    .replace(/\s*[（(][^（）()]*[）)]\s*$/, '')
    .trim();
}

function formatDuration(seconds) {
  const safeSeconds = Math.max(0, Number(seconds) || 0);
  const minutes = Math.floor(safeSeconds / 60);
  const restSeconds = safeSeconds % 60;

  if (minutes <= 0) {
    return `${restSeconds}秒`;
  }

  if (minutes < 60) {
    return restSeconds ? `${minutes}分${restSeconds}秒` : `${minutes}分`;
  }

  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes ? `${hours}小时${restMinutes}分` : `${hours}小时`;
}

function buildWeeklyMetric(item) {
  const quizCorrectCount = Number(item && item.weekly_correct_count || 0);
  const quizTimeSpent = Number(item && item.weekly_time_spent || 0);

  return {
    weekly_correct_count: quizCorrectCount,
    weekly_time_spent: quizTimeSpent,
    scoreText: `${quizCorrectCount}题`,
    timeText: `累计用时 ${formatDuration(quizTimeSpent)}`
  };
}

Page({
  data: {
    isGuestMode: false,
    userInfo: null,
    rankData: null,
    leaderboard: [],
    quizRes: null,
    todayStudyTime: 0,
    answeredProgress: 0,
    showWeeklyQuizBadge: false,
    showSubscriptionGuide: false,
    lotteryNotice: null,
    conferenceVideoNotice: null,
    // 施能量积分清零公告：首页常驻提醒条 + 每日一次的提示弹窗
    showEnergyExpireBanner: false,
    energyExpireNoticeVisible: false,
    // 认可计划
    recognitionRole: '',
    recognitionScore: 0,
    recognitionLevel: { level: '启明星', level_icon: '☆' },
    // 销售评分提醒（整月常驻卡片 + 月末工作日弹窗）
    showRatingReminder: false,
    ratingRatedCount: 0,
    ratingTotalCount: 0,
    ratingCardDesc: '',
    ratingPopupVisible: false,
    // 管理看板
    pendingReviewCount: 0,
    surveyProgress: null
  },

  clampProgress(answeredCount, totalCount) {
    const safeTotal = Number(totalCount) || 0;
    const safeAnswered = Number(answeredCount) || 0;

    if (safeTotal <= 0) {
      return 0;
    }

    return Math.min(100, Math.max(0, Math.floor((safeAnswered / safeTotal) * 100)));
  },

  onLoad() {
    this._isLoadingData = false;
  },

  onShow() {
    if (!app.ensureDisclaimer()) {
      return;
    }

    this.loadData();
    app.startPageAutoRefresh(this, {
      timerKey: '_liveRefreshTimer',
      intervalMs: 15000,
      refresh: () => this.loadData()
    });
  },

  onHide() {
    app.stopPageAutoRefresh(this, '_liveRefreshTimer');
  },

  onUnload() {
    app.stopPageAutoRefresh(this, '_liveRefreshTimer');
  },

  setGuestView() {
    this.setData({
      isGuestMode: true,
      userInfo: null,
      rankData: {
        nickname: '',
        company: '登录后查看专属学习数据',
        total_score: 0,
        available_energy: 0,
        weekly_correct_count: 0,
        weekly_time_spent: 0,
        scoreText: '0题',
        timeText: '用时 0秒',
        rank: '-'
      },
      leaderboard: [],
      quizRes: {
        answered_count: 0,
        total_count: 10
      },
      answeredProgress: 0,
      showWeeklyQuizBadge: false,
      lotteryNotice: null
    });
  },

  getWeeklyQuizSeenKey() {
    return buildWeeklyQuizSeenKey(app.globalData.userId);
  },

  getSeenWeeklyQuizDate() {
    try {
      return wx.getStorageSync(this.getWeeklyQuizSeenKey()) || '';
    } catch (err) {
      console.warn('get seen weekly quiz date failed:', err);
      return '';
    }
  },

  markWeeklyQuizSeen(quizDate) {
    const currentQuizDate = String(quizDate || '').trim();
    if (!currentQuizDate) return;

    try {
      wx.setStorageSync(this.getWeeklyQuizSeenKey(), currentQuizDate);
    } catch (err) {
      console.warn('mark weekly quiz seen failed:', err);
    }
  },

  async loadData() {
    if (this._isLoadingData) {
      return;
    }

    if (!app.globalData.userId && !app.getUserProfile()) {
      this.setGuestView();
      return;
    }

    const userId = app.globalData.userId;
    this._isLoadingData = true;

    try {
      try {
        await app.syncEnergyRedemptions(userId);
      } catch (syncErr) {
        console.warn('Home energy sync error:', syncErr);
      }

      // 用户资料刷新单独容错：token 失效或接口异常时降级到本地缓存，
      // 不阻断页面其它数据渲染，也不影响 15 秒自动刷新。
      let rankProfile = null;
      try {
        rankProfile = await app.refreshCurrentUserProfile({ skipAuthRedirect: true });
      } catch (profileErr) {
        console.warn('Home refresh profile error:', profileErr);
        rankProfile = app.globalData.userInfo || null;
      }

      if (!rankProfile) {
        // 拿不到任何用户资料（接口失败且无缓存）：保留当前界面，避免误判成游客视图
        return;
      }

      const rankData = await app.resolveAvatarFields(rankProfile, {
        avatarField: 'avatar_url',
        fileIdField: 'avatar_file_id'
      });

      const normalizedRankData = {
        ...rankData,
        avatar: rankData.avatar_url || rankData.avatar || '',
        ...buildWeeklyMetric(rankData),
        nickname: stripCompanySuffix(rankData.nickname) || rankData.nickname,
        real_name: stripCompanySuffix(rankData.real_name) || rankData.real_name
      };

      const userInfo = await app.resolveAvatarFields(rankProfile || app.globalData.userInfo || {}, {
        avatarField: 'avatar_url',
        fileIdField: 'avatar_file_id'
      });

      // 认可计划角色和积分
      const recognitionRole = userInfo.recognition_role || 'distributor';
      const recognitionScore = userInfo.recognition_score || 0;
      const recognitionLevel = this.getRecognitionLevel(recognitionScore);

      this.setData({
        isGuestMode: false,
        rankData: normalizedRankData,
        userInfo,
        recognitionRole,
        recognitionScore,
        recognitionLevel
      });

      const lbRes = await app.request({
        url: '/api/leaderboard?limit=3'
      });
      const resolvedLeaderboard = await app.resolveAvatarList(lbRes || [], {
        avatarField: 'avatar',
        fileIdField: 'avatar_file_id'
      });

      this.setData({
        leaderboard: resolvedLeaderboard.map((item) => ({
          ...item,
          ...buildWeeklyMetric(item),
          nickname: stripCompanySuffix(item.nickname) || item.nickname
        }))
      });

      const quizRes = await app.request({
        url: `/api/daily/quiz?user_id=${userId}`
      });

      this.setData({
        quizRes,
        answeredProgress: this.clampProgress(quizRes.answered_count, quizRes.total_count),
        showWeeklyQuizBadge: shouldShowWeeklyQuizBadge(quizRes.quiz_date, this.getSeenWeeklyQuizDate())
      });

      this.loadLotteryNotice();
      // 先取奖励弹窗状态，再判断积分清零公告，避免两个居中弹窗同时叠加
      await this.loadConferenceVideoNotice();
      this.checkEnergyExpireNotice();

      // 每周答题提醒：检查是否展示订阅引导条
      this.checkSubscriptionGuide();

      // 按角色加载认可计划数据
      if (recognitionRole === 'sales') {
        this.loadSalesRatingReminder();
      } else if (recognitionRole === 'manager') {
        this.loadManagerDashboard();
      }
    } catch (err) {
      console.error('Home loadData error:', err);
    } finally {
      this._isLoadingData = false;
    }
  },

  getSubGuideSeenKey() {
    return `subGuideDismissed_${app.globalData.userId || 'guest'}`;
  },

  todayString() {
    const now = new Date();
    const mm = String(now.getMonth() + 1).padStart(2, '0');
    const dd = String(now.getDate()).padStart(2, '0');
    return `${now.getFullYear()}-${mm}-${dd}`;
  },

  markSubGuideDismissed() {
    try {
      wx.setStorageSync(this.getSubGuideSeenKey(), this.todayString());
    } catch (err) {
      console.warn('mark sub guide dismissed failed:', err);
    }
  },

  async checkSubscriptionGuide() {
    if (app.globalData.guestMode || !app.globalData.userId) {
      return;
    }

    // 模板未配置时前端不弹订阅授权
    if (!env.subscriptionTemplateId) {
      return;
    }

    try {
      const res = await app.request({ url: '/api/subscription/status' });
      if (res && res.has_pending) {
        return;
      }

      // 当天已拒绝过则不再重复打扰
      let dismissed = '';
      try {
        dismissed = wx.getStorageSync(this.getSubGuideSeenKey()) || '';
      } catch (err) {
        dismissed = '';
      }
      if (dismissed === this.todayString()) {
        return;
      }

      this.setData({ showSubscriptionGuide: true });
    } catch (err) {
      console.warn('check subscription guide failed:', err);
    }
  },

  enableSubscriptionReminder() {
    if (!env.subscriptionTemplateId) {
      wx.showToast({ title: '提醒功能即将上线', icon: 'none' });
      return;
    }

    if (!app.requireLogin()) {
      return;
    }

    wx.requestSubscribeMessage({
      tmplIds: [env.subscriptionTemplateId],
      success: (res) => {
        if (res[env.subscriptionTemplateId] === 'accept') {
          app.request({
            url: '/api/subscription/auth',
            method: 'POST',
            data: { template_id: env.subscriptionTemplateId, auth_source: 'home' }
          })
            .then(() => {
              this.setData({ showSubscriptionGuide: false });
              wx.showToast({ title: '已开启每周提醒', icon: 'success' });
            })
            .catch(() => {
              wx.showToast({ title: '开启失败，请稍后重试', icon: 'none' });
            });
        } else {
          wx.showToast({ title: '已取消，需要时可再开启', icon: 'none' });
        }
        this.markSubGuideDismissed();
      },
      fail: () => {
        // 用户在系统层拒绝/关闭等，静默降级，不打扰
      }
    });
  },

  async loadLotteryNotice() {
    try {
      const result = await app.request({
        url: '/api/rewards/latest-notice',
        retryCount: 0
      });
      this.setData({
        lotteryNotice: result && result.has_notice ? result : null
      });
    } catch (err) {
      console.warn('Home lottery notice load failed:', err);
      this.setData({ lotteryNotice: null });
    }
  },

  async goToRewardRecordFromNotice() {
    if (!app.requireLogin()) return;
    const notice = this.data.lotteryNotice;

    if (notice && notice.notice_id) {
      this.setData({ lotteryNotice: null });
      try {
        await app.request({
          url: '/api/rewards/notices/read',
          method: 'POST',
          data: {
            reward_transaction_ids: notice.reward_transaction_ids || [],
            lottery_notice_ids: notice.lottery_notice_ids || []
          },
          retryCount: 0
        });
      } catch (err) {
        console.warn('mark reward notice read failed:', err);
      }
    }

    wx.navigateTo({ url: '/pages/reward-record/index' });
  },

  // 2026分销商大会拍视频奖励弹窗：进入首页时检查是否有未读活动奖励提醒
  async loadConferenceVideoNotice() {
    try {
      const result = await app.request({
        url: '/api/rewards/activity-notice',
        retryCount: 0
      });
      if (result && result.has_notice) {
        this.setData({ conferenceVideoNotice: result });
      }
    } catch (err) {
      console.warn('Home conference video notice load failed:', err);
    }
  },

  // 点击「知道了」：标记已读并关闭弹窗（下次不再弹）
  async closeConferenceVideoNotice() {
    const notice = this.data.conferenceVideoNotice;
    if (!notice || !notice.transaction_id) {
      this.setData({ conferenceVideoNotice: null });
      this.showPendingEnergyExpireNotice();
      this.showPendingRatingPopup();
      return;
    }

    this.setData({ conferenceVideoNotice: null });
    this.showPendingEnergyExpireNotice();
    this.showPendingRatingPopup();
    try {
      await app.request({
        url: '/api/rewards/notices/read',
        method: 'POST',
        data: { reward_transaction_ids: [notice.transaction_id] },
        retryCount: 0
      });
    } catch (err) {
      console.warn('mark conference video notice read failed:', err);
    }
  },

  // ============ 施能量积分清零公告（2026-12-31 24:00） ============
  isEnergyExpireNoticeActive() {
    // 截止时间：2026-12-31 23:59:59（本地时间），过期后不再展示
    return new Date() <= new Date(2026, 11, 31, 23, 59, 59);
  },

  getEnergyExpirePopupKey() {
    return `energyExpirePopup_2026_${app.globalData.userId || 'guest'}`;
  },

  // 首页加载用户信息后调用：显示常驻提醒条，并按「每天一次」弹提示窗
  checkEnergyExpireNotice() {
    if (app.globalData.guestMode || !app.globalData.userId) {
      return;
    }

    if (!this.isEnergyExpireNoticeActive()) {
      this.setData({ showEnergyExpireBanner: false, energyExpireNoticeVisible: false });
      return;
    }

    // 常驻提醒条：截至 12-31 前一直显示，不随关闭动作消失
    this.setData({ showEnergyExpireBanner: true });

    // 当天已弹过则不再打扰
    let lastShownDate = '';
    try {
      lastShownDate = wx.getStorageSync(this.getEnergyExpirePopupKey()) || '';
    } catch (err) {
      lastShownDate = '';
    }
    if (lastShownDate === this.todayString()) {
      return;
    }

    // 与奖励弹窗互斥：先记挂起，等奖励弹窗关闭后再弹
    if (this.data.conferenceVideoNotice) {
      this._pendingEnergyExpirePopup = true;
      return;
    }

    this.showEnergyExpirePopup();
  },

  showEnergyExpirePopup() {
    try {
      wx.setStorageSync(this.getEnergyExpirePopupKey(), this.todayString());
    } catch (err) {
      console.warn('mark energy expire popup shown failed:', err);
    }
    this.setData({ energyExpireNoticeVisible: true });
  },

  showPendingEnergyExpireNotice() {
    if (!this._pendingEnergyExpirePopup) {
      return;
    }
    this._pendingEnergyExpirePopup = false;
    if (this.isEnergyExpireNoticeActive()) {
      this.showEnergyExpirePopup();
    }
  },

  closeEnergyExpireNotice() {
    this.setData({ energyExpireNoticeVisible: false });
    this.showPendingRatingPopup();
  },

  goToEnergyMallFromExpireNotice() {
    this.setData({ energyExpireNoticeVisible: false });
    this.showPendingRatingPopup();
    wx.switchTab({ url: '/pages/energy-mall/index' });
  },

  goToQuestionBank() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/question-bank/question-bank' });
  },

  goToKnowledge() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/knowledge/index' });
  },

  goToDaily() {
    if (!app.requireLogin()) return;
    this.markWeeklyQuizSeen(this.data.quizRes && this.data.quizRes.quiz_date);
    this.setData({ showWeeklyQuizBadge: false });
    wx.navigateTo({ url: '/pages/quiz/quiz' });
  },

  // ── 分销商大会入口（已移除：新方案为扫码直达，不设首页入口）──────────────
  goToLeaderboard() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/leaderboard/leaderboard' });
  },

  goToCertificateQuery() {
    wx.navigateTo({
      url: '/pages/certificate/index'
    });
  },

  // ── 认可计划辅助函数 ─────────────────────────────────────────────────────

  getRecognitionLevel(score) {
    const s = score || 0;
    if (s <= 100) return { level: '启明星', level_icon: '☆' };
    if (s <= 300) return { level: '灿星', level_icon: '★' };
    if (s <= 600) return { level: '耀星', level_icon: '✦' };
    return { level: '极星', level_icon: '✧' };
  },

  // ── 销售评分提醒 ─────────────────────────────────────────────────────────

  getRatingPopupStorageKey() {
    return `salesRatingPopupAt:${app.globalData.userId || 'guest'}`;
  },

  // 读取上次弹窗时间（毫秒时间戳），无记录或数据损坏时返回 0
  getRatingPopupShownAt() {
    try {
      const stored = Number(wx.getStorageSync(this.getRatingPopupStorageKey()));
      return Number.isFinite(stored) && stored > 0 ? stored : 0;
    } catch (err) {
      return 0;
    }
  },

  // 拉取评分进度：rated_count / total_count 为后端真实进度（口径=当前专员人数）
  async loadSalesRatingReminder() {
    try {
      const result = await app.request({
        url: '/api/recognition/surveys/status',
        retryCount: 0
      });

      const totalCount = Math.max(0, Number(result && result.total_count) || 0);
      const ratedCount = Math.min(totalCount, Math.max(0, Number(result && result.rated_count) || 0));
      // 「完成」口径：本月提交过至少 1 条即算完成（销售只需评有对接的专员，不要求评满）
      const submittedAtLeastOne = ratedCount >= 1;
      const cardDesc = ratedCount >= totalCount && totalCount > 0
        ? `本月已评 ${ratedCount}/${totalCount} 位，感谢您的反馈`
        : `本月已评 ${ratedCount}/${totalCount} 位，可继续评分`;

      // 未拿到有效总数前不允许弹窗，避免接口异常时误弹
      this._ratingTotalCount = totalCount;
      this._ratingSubmitted = submittedAtLeastOne;

      this.setData({
        ratingRatedCount: ratedCount,
        ratingTotalCount: totalCount,
        ratingCardDesc: cardDesc,
        // 卡片整月常驻（销售可能继续评其他人）；无可评专员时才不显示
        showRatingReminder: totalCount > 0
      });

      this.checkRatingPopup();
    } catch (err) {
      console.warn('Rating reminder load failed:', err);
      this.setData({ showRatingReminder: false });
      this._ratingTotalCount = undefined;
    }
  },

  // 弹窗条件：末 3 个工作日 + 本月还没提交过评分 + 当天未弹过 + 无其它居中弹窗
  checkRatingPopup() {
    if (app.globalData.guestMode || !app.globalData.userId) {
      return;
    }
    if (typeof this._ratingTotalCount !== 'number') {
      return;
    }
    if (this._ratingTotalCount <= 0 || this._ratingSubmitted) {
      return;
    }
    if (this.data.ratingPopupVisible) {
      return;
    }
    if (!isInLastWorkdaysOfMonth()) {
      return;
    }

    // 按上海时区的自然日去重：每天最多弹一次
    const shownAt = this.getRatingPopupShownAt();
    if (shownAt && isSameShanghaiDay(shownAt, Date.now())) {
      return;
    }

    // 与奖励/积分清零弹窗互斥，叠加会盖成两层，排队到它们关闭后再弹
    if (this.data.conferenceVideoNotice || this.data.energyExpireNoticeVisible) {
      this._pendingRatingPopup = true;
      return;
    }

    this.showRatingPopup();
  },

  showRatingPopup() {
    this._pendingRatingPopup = false;
    try {
      wx.setStorageSync(this.getRatingPopupStorageKey(), Date.now());
    } catch (err) {
      // 写失败只会导致下次进首页重复弹一次，不影响功能
      console.warn('mark rating popup shown failed:', err);
    }
    this.setData({ ratingPopupVisible: true });
  },

  showPendingRatingPopup() {
    if (!this._pendingRatingPopup) {
      return;
    }
    this._pendingRatingPopup = false;
    this.checkRatingPopup();
  },

  closeRatingPopup() {
    this.setData({ ratingPopupVisible: false });
    this.showPendingEnergyExpireNotice();
  },

  goToSalesRatingFromPopup() {
    this.setData({ ratingPopupVisible: false });
    this.goToSalesRating();
  },

  async loadManagerDashboard() {
    try {
      const [submissions, progress] = await Promise.all([
        app.request({ url: '/api/recognition/submissions/all?status=submitted', retryCount: 0 }),
        app.request({ url: '/api/recognition/surveys/progress', retryCount: 0 })
      ]);
      this.setData({
        pendingReviewCount: Array.isArray(submissions) ? submissions.length : 0,
        surveyProgress: progress
      });
    } catch (err) {
      console.warn('Manager dashboard load failed:', err);
    }
  },

  // ── 认可计划导航 ─────────────────────────────────────────────────────────

  goToRecognitionSubmit() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/recognition/submit/submit' });
  },

  goToRecognitionMyAwards() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/recognition/my-awards/my-awards' });
  },

  goToRecognitionRanking() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/recognition/ranking/ranking' });
  },

  goToSalesRating() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/recognition/sales-rate/sales-rate' });
  },

  goToSurveyResults() {
    if (!app.requireLogin()) return;
    wx.navigateTo({ url: '/pages/recognition/survey-detail/survey-detail' });
  },

  goToManagerReview() {
    if (!app.requireLogin()) return;
    // 审核功能在网页端管理后台，小程序内无审核页面；
    // 复制后台地址提示经理到电脑端审核，而不是跳转到专员的申报页。
    const adminUrl = 'https://faq-backend-229183-5-1407839340.sh.run.tcloudbase.com/admin';
    wx.setClipboardData({
      data: adminUrl,
      success: () => {
        wx.showModal({
          title: '请在电脑端审核',
          content: '申报审核需要在网页端管理后台进行。后台地址已复制到剪贴板，请粘贴到电脑浏览器打开，登录后进入「认可计划管理 → 审核申报」。',
          showCancel: false,
          confirmText: '知道了'
        });
      }
    });
  },

  onShareAppMessage() {
    return {};
  }
});
