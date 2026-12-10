const app = getApp();
const { formatTime } = require('../../utils/format');

Page({
  data: {
    id: null,
    loading: true,
    error: '',
    item: null,
    content: '',
    tags: [],
    ownerName: '',
    isOwner: false,
    updatedAtText: '',
    shareText: ''
  },

  onLoad(options) {
    if (!app.requireLogin()) return;
    const id = options && options.id ? Number(options.id) : null;
    this._firstShow = true;
    this.setData({ id });
    if (!id) {
      this.setData({ loading: false, error: '收藏不存在' });
      return;
    }
    this.loadDetail();
  },

  onShow() {
    if (!this._firstShow && this.data.id) {
      this.loadDetail();
    }
    this._firstShow = false;
  },

  async loadDetail() {
    this.setData({ loading: true, error: '' });
    try {
      const data = await app.request({ url: `/api/favorites/${this.data.id}` });
      const isOwner = !!data.is_owner;
      const targets = data.share_targets || [];
      const shareText = isOwner
        ? (targets.length
            ? `共享给：${targets.map((target) => target.name).join('、')}`
            : '仅自己可见')
        : `由 ${(data.owner && data.owner.name) || '同事'} 共享`;

      this.setData({
        loading: false,
        item: data,
        content: data.content || '',
        tags: data.tags || [],
        ownerName: (data.owner && data.owner.name) || '同事',
        isOwner,
        updatedAtText: formatTime(data.updated_at),
        shareText
      });
    } catch (err) {
      console.error('Favorite detail load error:', err);
      this.setData({
        loading: false,
        item: null,
        error: '内容不存在或共享已取消'
      });
    }
  },

  copyContent() {
    if (!this.data.item) return;
    wx.setClipboardData({
      data: this.data.item.content || '',
      success: () => wx.showToast({ title: '已复制', icon: 'success' }),
      fail: () => wx.showToast({ title: '复制失败', icon: 'none' })
    });
  },

  goToEdit() {
    if (!this.data.id) return;
    wx.navigateTo({ url: `/pages/favorites/edit?id=${this.data.id}` });
  },

  adjustShare() {
    if (!this.data.id) return;
    wx.navigateTo({ url: `/pages/favorites/edit?id=${this.data.id}` });
  },

  deleteItem() {
    if (!this.data.id) return;
    wx.showModal({
      title: '删除收藏',
      content: '删除后，其他成员也将无法再查看这条共享内容。确认删除？',
      confirmColor: '#e11d48',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await app.request({
            url: `/api/favorites/${this.data.id}`,
            method: 'DELETE'
          });
          wx.showToast({ title: '已删除', icon: 'success' });
          setTimeout(() => {
            wx.navigateBack({
              fail: () => wx.reLaunch({ url: '/pages/favorites/index' })
            });
          }, 400);
        } catch (err) {
          console.error('Favorite delete error:', err);
          wx.showToast({ title: '删除失败', icon: 'none' });
        }
      }
    });
  },

  goBack() {
    wx.navigateBack({
      fail: () => wx.reLaunch({ url: '/pages/favorites/index' })
    });
  }
});
