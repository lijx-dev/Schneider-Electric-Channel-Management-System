const app = getApp();

Page({
  data: {
    loading: true,
    groups: []
  },

  onLoad() {
    if (!app.requireLogin()) return;
    this.loadGroups();
  },

  onShow() {
    if (this._loaded) {
      this.loadGroups();
    }
    this._loaded = true;
  },

  async loadGroups() {
    this.setData({ loading: true });
    try {
      const res = await app.request({ url: '/api/favorite-groups' });
      const data = res && res.items ? res : (res && res.data) || {};
      const groups = (data.items || []).map((group) => ({
        ...group,
        roleText: group.my_role === 'owner' ? '组长' : '成员',
        ownerName: (group.owner && group.owner.name) || ''
      }));
      this.setData({ groups, loading: false });
    } catch (err) {
      console.error('Groups load error:', err);
      this.setData({ loading: false, groups: [] });
      wx.showToast({ title: '加载失败', icon: 'none' });
    }
  },

  createGroup() {
    wx.showModal({
      title: '创建共享小组',
      editable: true,
      placeholderText: '请输入小组名称',
      confirmColor: '#00B050',
      success: async (res) => {
        if (!res.confirm) return;
        const name = String(res.content || '').trim();
        if (!name) {
          wx.showToast({ title: '请输入小组名称', icon: 'none' });
          return;
        }
        try {
          const group = await app.request({
            url: '/api/favorite-groups',
            method: 'POST',
            data: { name }
          });
          wx.showToast({ title: '已创建', icon: 'success' });
          this.loadGroups();
          if (group && group.id) {
            setTimeout(() => {
              wx.navigateTo({
                url: `/pages/favorites/groups/detail?id=${group.id}`
              });
            }, 400);
          }
        } catch (err) {
          console.error('Group create error:', err);
          const message = (err && (err.detail || err.message)) || '创建失败';
          wx.showToast({ title: message, icon: 'none' });
        }
      }
    });
  },

  goToDetail(e) {
    const id = e.currentTarget.dataset.id;
    if (!id) return;
    wx.navigateTo({ url: `/pages/favorites/groups/detail?id=${id}` });
  },

  goToFavorites() {
    wx.navigateTo({ url: '/pages/favorites/index' });
  }
});
