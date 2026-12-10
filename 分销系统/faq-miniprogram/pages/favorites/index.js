const app = getApp();
const { formatTime } = require('../../utils/format');

Page({
  data: {
    loading: true,
    loadingMore: false,
    items: [],
    scope: 'all',
    keyword: '',
    tags: [],
    activeTagId: null,
    page: 1,
    pageSize: 20,
    total: 0,
    hasMore: false,
    groupId: null,
    groupName: '',
    isGroupView: false
  },

  onLoad(options) {
    if (!app.requireLogin()) return;
    const opts = options || {};
    const groupId = opts.group_id ? Number(opts.group_id) : null;
    const isGroupView = !!(groupId && opts.scope === 'group');
    let groupName = '小组共享内容';
    if (opts.title) {
      try {
        groupName = decodeURIComponent(opts.title);
      } catch (err) {
        groupName = opts.title;
      }
    }

    this._searchTimer = null;
    this._firstShow = true;
    this.setData({
      groupId: isGroupView ? groupId : null,
      groupName,
      isGroupView,
      scope: isGroupView ? 'group' : 'all'
    });

    this.loadTags();
    this.loadList(true);
  },

  onShow() {
    if (!this._firstShow) {
      this.loadList(true);
    }
    this._firstShow = false;
  },

  onUnload() {
    if (this._searchTimer) {
      clearTimeout(this._searchTimer);
    }
  },

  onPullDownRefresh() {
    this.loadList(true).finally(() => wx.stopPullDownRefresh());
  },

  onReachBottom() {
    if (this.data.hasMore && !this.data.loadingMore) {
      this.loadList(false);
    }
  },

  buildQuery(page) {
    const params = [
      `scope=${this.data.scope}`,
      `page=${page}`,
      `page_size=${this.data.pageSize}`
    ];
    if (this.data.groupId) {
      params.push(`group_id=${this.data.groupId}`);
    }
    if (this.data.keyword) {
      params.push(`keyword=${encodeURIComponent(this.data.keyword)}`);
    }
    if (this.data.activeTagId) {
      params.push(`tag_id=${this.data.activeTagId}`);
    }
    return params.join('&');
  },

  async loadList(reset) {
    if (this.data.loadingMore && !reset) return;
    const page = reset ? 1 : this.data.page + 1;
    this.setData(reset ? { loading: true } : { loadingMore: true });

    try {
      const res = await app.request({
        url: `/api/favorites?${this.buildQuery(page)}`
      });
      const data = res && res.items ? res : (res && res.data) || {};
      const rows = (data.items || []).map((item) => {
        const shareCount = Number(item.share_count) || 0;
        return {
          ...item,
          preview: item.content_preview || '（空内容）',
          ownerName: (item.owner && item.owner.name) || '同事',
          tagNames: (item.tags || []).map((tag) => tag.name),
          updatedAtText: formatTime(item.updated_at),
          shareText: item.is_owner
            ? (shareCount ? `已共享 ${shareCount} 处` : '仅自己可见')
            : '来自共享'
        };
      });

      this.setData({
        items: reset ? rows : this.data.items.concat(rows),
        page,
        total: Number(data.total) || 0,
        hasMore: !!data.has_more,
        loading: false,
        loadingMore: false
      });
    } catch (err) {
      console.error('Favorites load error:', err);
      this.setData({ loading: false, loadingMore: false });
      if (reset) {
        this.setData({ items: [], total: 0, hasMore: false });
      }
      wx.showToast({ title: '加载失败', icon: 'none' });
    }
  },

  async loadTags() {
    try {
      const res = await app.request({ url: '/api/favorites/tags' });
      const data = res && res.items ? res : (res && res.data) || {};
      this.setData({ tags: data.items || [] });
    } catch (err) {
      console.warn('Favorites tags load error:', err);
    }
  },

  onSearchInput(e) {
    const keyword = (e.detail && e.detail.value) || '';
    this.setData({ keyword });
    if (this._searchTimer) {
      clearTimeout(this._searchTimer);
    }
    this._searchTimer = setTimeout(() => this.loadList(true), 300);
  },

  clearSearch() {
    if (this._searchTimer) {
      clearTimeout(this._searchTimer);
    }
    this.setData({ keyword: '' }, () => this.loadList(true));
  },

  switchScope(e) {
    const scope = e.currentTarget.dataset.scope;
    if (!scope || scope === this.data.scope) return;
    this.setData({ scope, activeTagId: null }, () => this.loadList(true));
  },

  selectTag(e) {
    const id = Number(e.currentTarget.dataset.id);
    if (!id) return;
    this.setData(
      { activeTagId: this.data.activeTagId === id ? null : id },
      () => this.loadList(true)
    );
  },

  goToCreate() {
    wx.navigateTo({ url: '/pages/favorites/edit' });
  },

  goToDetail(e) {
    const id = e.currentTarget.dataset.id;
    if (!id) return;
    wx.navigateTo({ url: `/pages/favorites/detail?id=${id}` });
  },

  goToGroups() {
    wx.navigateTo({ url: '/pages/favorites/groups/index' });
  },

  goBack() {
    wx.navigateBack({
      fail: () => wx.reLaunch({ url: '/pages/favorites/index' })
    });
  }
});
