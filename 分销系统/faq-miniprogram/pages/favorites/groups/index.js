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
      return groups;
    } catch (err) {
      console.error('Groups load error:', err);
      this.setData({ loading: false, groups: [] });
      wx.showToast({ title: '加载失败', icon: 'none' });
      return [];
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
        if (this._creatingGroup) return;
        this._creatingGroup = true;
        try {
          const group = await app.request({
            url: '/api/favorite-groups',
            method: 'POST',
            data: { name },
            // 创建不是幂等操作，网络抖动时不能自动重试，否则会重复创建。
            retryCount: 0
          });
          wx.showToast({
            title: group && group.already_exists ? '小组已存在，已打开' : '已创建',
            icon: group && group.already_exists ? 'none' : 'success'
          });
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
          // 首次请求可能已在服务端创建成功但响应丢失；按名称回查，
          // 找到则直接打开，避免用户反复看到“已存在同名小组”。
          const groups = await this.loadGroups();
          const existing = (groups || []).find(
            (item) => item.name === name && item.my_role === 'owner'
          );
          if (existing) {
            wx.showToast({ title: '小组已创建，已打开', icon: 'none' });
            setTimeout(() => {
              wx.navigateTo({
                url: `/pages/favorites/groups/detail?id=${existing.id}`
              });
            }, 400);
            return;
          }
          const message = (err && (err.detail || err.message)) || '创建失败';
          wx.showToast({ title: message, icon: 'none' });
        } finally {
          this._creatingGroup = false;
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
