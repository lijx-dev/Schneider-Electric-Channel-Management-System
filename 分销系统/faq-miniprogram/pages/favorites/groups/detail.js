const app = getApp();

Page({
  data: {
    id: null,
    loading: true,
    error: '',
    group: null,
    members: [],
    myRole: 'member',
    isOwner: false,
    showAddMember: false,
    memberKeyword: '',
    memberSearching: false,
    memberSearched: false,
    memberCandidates: [],
    addingMemberId: ''
  },

  onLoad(options) {
    if (!app.requireLogin()) return;
    const id = options && options.id ? Number(options.id) : null;
    this._firstShow = true;
    this.setData({ id });
    if (!id) {
      this.setData({ loading: false, error: '小组不存在' });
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
      const data = await app.request({
        url: `/api/favorite-groups/${this.data.id}`
      });
      const isOwner = data.my_role === 'owner';
      const currentUserId = app.globalData.userId || '';
      const members = (data.members || []).map((member) => {
        const isSelf = member.user_id === currentUserId;
        const isGroupOwner = member.role === 'owner';
        return {
          ...member,
          roleText: isGroupOwner ? '组长' : '成员',
          isSelf,
          isGroupOwner,
          initial: String(member.name || '?').slice(0, 1),
          canRemove: isOwner && !isSelf && !isGroupOwner,
          canTransfer: isOwner && !isSelf && !isGroupOwner
        };
      });

      this.setData({
        loading: false,
        group: data,
        members,
        myRole: data.my_role,
        isOwner
      });
    } catch (err) {
      console.error('Group detail load error:', err);
      this.setData({
        loading: false,
        group: null,
        members: [],
        error: '小组不存在或你不是小组成员'
      });
    }
  },

  goToContent() {
    if (!this.data.group) return;
    const title = encodeURIComponent(this.data.group.name || '小组共享内容');
    wx.navigateTo({
      url: `/pages/favorites/index?scope=group&group_id=${this.data.group.id}&title=${title}`
    });
  },

  renameGroup() {
    if (!this.data.id) return;
    wx.showModal({
      title: '修改小组名称',
      editable: true,
      placeholderText: '请输入新的小组名称',
      confirmColor: '#00B050',
      success: async (res) => {
        if (!res.confirm) return;
        const name = String(res.content || '').trim();
        if (!name) {
          wx.showToast({ title: '请输入小组名称', icon: 'none' });
          return;
        }
        try {
          await app.request({
            url: `/api/favorite-groups/${this.data.id}`,
            method: 'PUT',
            data: { name }
          });
          wx.showToast({ title: '已修改', icon: 'success' });
          this.loadDetail();
        } catch (err) {
          console.error('Group rename error:', err);
          wx.showToast({
            title: (err && (err.detail || err.message)) || '修改失败',
            icon: 'none'
          });
        }
      }
    });
  },

  toggleAddMember() {
    if (!this.data.id) return;
    this.setData({
      showAddMember: !this.data.showAddMember,
      memberKeyword: '',
      memberCandidates: [],
      memberSearched: false
    });
  },

  onMemberKeywordInput(e) {
    this.setData({ memberKeyword: (e.detail && e.detail.value) || '' });
  },

  async searchMembers() {
    const keyword = String(this.data.memberKeyword || '').trim();
    if (!keyword) {
      wx.showToast({ title: '请输入姓名', icon: 'none' });
      return;
    }
    if (this.data.memberSearching || !this.data.id) return;

    this.setData({ memberSearching: true });
    try {
      const res = await app.request({
        url: `/api/favorite-groups/${this.data.id}/member-candidates?keyword=${encodeURIComponent(keyword)}`
      });
      const data = res && res.items ? res : (res && res.data) || {};
      this.setData({
        memberCandidates: data.items || [],
        memberSearched: true,
        memberSearching: false
      });
    } catch (err) {
      console.error('Group member search error:', err);
      this.setData({ memberSearching: false, memberSearched: true });
      wx.showToast({ title: '搜索失败', icon: 'none' });
    }
  },

  async addSearchedMember(e) {
    const userId = e.currentTarget.dataset.id;
    if (!userId || !this.data.id || this.data.addingMemberId) return;

    this.setData({ addingMemberId: userId });
    try {
      const result = await app.request({
        url: `/api/favorite-groups/${this.data.id}/members`,
        method: 'POST',
        data: { user_id: userId }
      });
      wx.showToast({
        title: result && result.already_member ? '该用户已在小组中' : '已添加',
        icon: 'success'
      });
      this.setData({
        showAddMember: false,
        memberKeyword: '',
        memberCandidates: [],
        memberSearched: false,
        addingMemberId: ''
      });
      this.loadDetail();
    } catch (err) {
      console.error('Group member add error:', err);
      this.setData({ addingMemberId: '' });
      wx.showToast({
        title: (err && (err.detail || err.message)) || '添加失败',
        icon: 'none'
      });
    }
  },

  removeMember(e) {
    const userId = e.currentTarget.dataset.id;
    const name = e.currentTarget.dataset.name || '该成员';
    if (!userId || !this.data.id) return;
    wx.showModal({
      title: '移除成员',
      content: `确认将 ${name} 移出小组？其共享给本组的内容也会一并撤销。`,
      confirmColor: '#e11d48',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await app.request({
            url: `/api/favorite-groups/${this.data.id}/members/${userId}`,
            method: 'DELETE'
          });
          wx.showToast({ title: '已移除', icon: 'success' });
          this.loadDetail();
        } catch (err) {
          console.error('Group member remove error:', err);
          wx.showToast({
            title: (err && (err.detail || err.message)) || '移除失败',
            icon: 'none'
          });
        }
      }
    });
  },

  transferOwner(e) {
    const userId = e.currentTarget.dataset.id;
    const name = e.currentTarget.dataset.name || '该成员';
    if (!userId || !this.data.id) return;
    wx.showModal({
      title: '转让组长',
      content: `确认将组长转让给 ${name}？转让后你将成为普通成员。`,
      confirmColor: '#00B050',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await app.request({
            url: `/api/favorite-groups/${this.data.id}/owner`,
            method: 'PUT',
            data: { user_id: userId }
          });
          wx.showToast({ title: '已转让', icon: 'success' });
          this.loadDetail();
        } catch (err) {
          console.error('Group owner transfer error:', err);
          wx.showToast({
            title: (err && (err.detail || err.message)) || '转让失败',
            icon: 'none'
          });
        }
      }
    });
  },

  leaveGroup() {
    if (!this.data.id) return;
    const currentUserId = app.globalData.userId;
    if (!currentUserId) return;
    wx.showModal({
      title: '退出小组',
      content: '退出后，你共享给该组的内容将被撤销。确认退出？',
      confirmColor: '#e11d48',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await app.request({
            url: `/api/favorite-groups/${this.data.id}/members/${currentUserId}`,
            method: 'DELETE'
          });
          wx.showToast({ title: '已退出', icon: 'success' });
          setTimeout(() => wx.navigateBack(), 400);
        } catch (err) {
          console.error('Group leave error:', err);
          wx.showToast({
            title: (err && (err.detail || err.message)) || '退出失败',
            icon: 'none'
          });
        }
      }
    });
  },

  dissolveGroup() {
    if (!this.data.id) return;
    wx.showModal({
      title: '解散小组',
      content: '解散后，组内所有共享关系将失效，成员将被移出。确认解散？',
      confirmColor: '#e11d48',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await app.request({
            url: `/api/favorite-groups/${this.data.id}`,
            method: 'DELETE'
          });
          wx.showToast({ title: '已解散', icon: 'success' });
          setTimeout(() => wx.navigateBack(), 400);
        } catch (err) {
          console.error('Group dissolve error:', err);
          wx.showToast({
            title: (err && (err.detail || err.message)) || '解散失败',
            icon: 'none'
          });
        }
      }
    });
  },

  goBack() {
    wx.navigateBack({
      fail: () => wx.reLaunch({ url: '/pages/favorites/groups/index' })
    });
  }
});
