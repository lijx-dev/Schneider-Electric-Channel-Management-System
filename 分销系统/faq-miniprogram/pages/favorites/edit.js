const app = getApp();

const MAX_CONTENT_LENGTH = 5000;
const MAX_TAGS = 10;

Page({
  data: {
    id: null,
    isEdit: false,
    loading: true,
    saving: false,
    content: '',
    contentLength: 0,
    tags: [],
    tagInput: '',
    tagSuggestions: [],
    visibility: 'private',
    groups: [],
    coMembers: [],
    selectedGroupIds: [],
    selectedUserIds: [],
    selectedGroupMap: {},
    selectedUserMap: {},
    shareTargets: [],
    externalTargets: [],
    selectedPhones: [],
    sharePhoneInput: ''
  },

  onLoad(options) {
    if (!app.requireLogin()) return;
    const opts = options || {};
    const id = opts.id ? Number(opts.id) : null;
    this._wasEditing = !!id;
    this.setData({ id, isEdit: !!id });
    this.loadTagSuggestions();
    this.loadTargetOptions();
    if (id) {
      this.loadDetail();
    } else {
      this.setData({ loading: false });
    }
  },

  async loadTagSuggestions() {
    try {
      const res = await app.request({ url: '/api/favorites/tags' });
      const data = res && res.items ? res : (res && res.data) || {};
      this.setData({
        tagSuggestions: (data.items || []).map((item) => item.name)
      });
    } catch (err) {
      console.warn('Tag suggestions load error:', err);
    }
  },

  async loadTargetOptions() {
    try {
      const res = await app.request({ url: '/api/favorite-groups' });
      const data = res && res.items ? res : (res && res.data) || {};
      this.setData({ groups: data.items || [] });
    } catch (err) {
      console.warn('Groups load error:', err);
    }

    try {
      const res = await app.request({ url: '/api/favorite-groups/co-members' });
      const data = res && res.items ? res : (res && res.data) || {};
      this.setData({ coMembers: data.items || [] }, () => {
        this.refreshExternalTargets();
      });
    } catch (err) {
      console.warn('Co-members load error:', err);
    }
  },

  refreshExternalTargets() {
    const memberIds = new Set(this.data.coMembers.map((member) => member.id));
    const externalTargets = (this.data.shareTargets || []).filter(
      (target) =>
        target.target_type === 'user' && !memberIds.has(String(target.target_id))
    );
    this.setData({ externalTargets });
  },

  async loadDetail() {
    try {
      const data = await app.request({ url: `/api/favorites/${this.data.id}` });
      if (!data || !data.is_owner) {
        wx.showToast({ title: '无权编辑该收藏', icon: 'none' });
        setTimeout(() => wx.navigateBack(), 600);
        return;
      }

      const tags = (data.tags || []).map((tag) => tag.name);
      const targets = data.share_targets || [];
      const selectedGroupIds = targets
        .filter((target) => target.target_type === 'group')
        .map((target) => Number(target.target_id))
        .filter((id) => !!id);
      const selectedUserIds = targets
        .filter((target) => target.target_type === 'user')
        .map((target) => String(target.target_id));

      const selectedGroupMap = {};
      selectedGroupIds.forEach((id) => {
        selectedGroupMap[id] = true;
      });
      const selectedUserMap = {};
      selectedUserIds.forEach((id) => {
        selectedUserMap[id] = true;
      });

      this.setData({
        content: data.content || '',
        contentLength: (data.content || '').length,
        tags,
        visibility: targets.length ? 'shared' : 'private',
        selectedGroupIds,
        selectedUserIds,
        selectedGroupMap,
        selectedUserMap,
        shareTargets: targets,
        loading: false
      });
      this.refreshExternalTargets();
    } catch (err) {
      console.error('Favorite detail load error:', err);
      wx.showToast({ title: '加载失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },

  onContentInput(e) {
    const content = (e.detail && e.detail.value) || '';
    this.setData({ content, contentLength: content.length });
  },

  pasteFromClipboard() {
    wx.getClipboardData({
      success: (res) => {
        const text = (res && res.data) || '';
        if (!text) {
          wx.showToast({ title: '剪贴板没有可粘贴的文字', icon: 'none' });
          return;
        }
        const content = this.data.content
          ? `${this.data.content}\n${text}`
          : text;
        const clipped = content.slice(0, MAX_CONTENT_LENGTH);
        this.setData({ content: clipped, contentLength: clipped.length });
        if (content.length > MAX_CONTENT_LENGTH) {
          wx.showToast({ title: '内容已截断到5000字', icon: 'none' });
        }
      },
      fail: () => wx.showToast({ title: '读取剪贴板失败', icon: 'none' })
    });
  },

  onTagInput(e) {
    this.setData({ tagInput: (e.detail && e.detail.value) || '' });
  },

  addTag() {
    const name = String(this.data.tagInput || '').trim();
    if (!name) return;
    if (name.length > 30) {
      wx.showToast({ title: '单个标签不能超过30字', icon: 'none' });
      return;
    }
    if (this.data.tags.length >= MAX_TAGS) {
      wx.showToast({ title: `最多${MAX_TAGS}个标签`, icon: 'none' });
      return;
    }
    const exists = this.data.tags.some(
      (tag) => tag.toLowerCase() === name.toLowerCase()
    );
    if (exists) {
      this.setData({ tagInput: '' });
      return;
    }
    this.setData({
      tags: this.data.tags.concat(name),
      tagInput: ''
    });
  },

  useSuggestion(e) {
    const name = e.currentTarget.dataset.name;
    if (!name) return;
    this.setData({ tagInput: name }, () => this.addTag());
  },

  removeTag(e) {
    const index = Number(e.currentTarget.dataset.index);
    if (Number.isNaN(index)) return;
    const tags = this.data.tags.slice();
    tags.splice(index, 1);
    this.setData({ tags });
  },

  setVisibility(e) {
    const value = e.currentTarget.dataset.value;
    if (value !== 'private' && value !== 'shared') return;
    this.setData({ visibility: value });
  },

  toggleGroup(e) {
    const id = Number(e.currentTarget.dataset.id);
    if (!id) return;
    const selected = this.data.selectedGroupIds.slice();
    const selectedMap = { ...this.data.selectedGroupMap };
    const index = selected.indexOf(id);
    if (index >= 0) {
      selected.splice(index, 1);
      delete selectedMap[id];
    } else {
      selected.push(id);
      selectedMap[id] = true;
    }
    this.setData({ selectedGroupIds: selected, selectedGroupMap: selectedMap });
  },

  toggleMember(e) {
    const id = String(e.currentTarget.dataset.id || '');
    if (!id) return;
    const selected = this.data.selectedUserIds.slice();
    const selectedMap = { ...this.data.selectedUserMap };
    const index = selected.indexOf(id);
    if (index >= 0) {
      selected.splice(index, 1);
      delete selectedMap[id];
    } else {
      selected.push(id);
      selectedMap[id] = true;
    }
    this.setData({ selectedUserIds: selected, selectedUserMap: selectedMap });
  },

  onSharePhoneInput(e) {
    const sharePhoneInput = String((e.detail && e.detail.value) || '').replace(/\D/g, '');
    this.setData({ sharePhoneInput });
  },

  addSharePhone() {
    const phone = String(this.data.sharePhoneInput || '').replace(/\D/g, '');
    if (phone.length !== 11) {
      wx.showToast({ title: '请输入11位手机号', icon: 'none' });
      return;
    }
    if (this.data.selectedPhones.indexOf(phone) >= 0) {
      this.setData({ sharePhoneInput: '' });
      return;
    }
    this.setData({
      selectedPhones: this.data.selectedPhones.concat(phone),
      sharePhoneInput: ''
    });
  },

  removeSharePhone(e) {
    const index = Number(e.currentTarget.dataset.index);
    if (Number.isNaN(index)) return;
    const phones = this.data.selectedPhones.slice();
    phones.splice(index, 1);
    this.setData({ selectedPhones: phones });
  },

  removeExternalTarget(e) {
    const userId = String(e.currentTarget.dataset.id || '');
    if (!userId) return;
    const selected = this.data.selectedUserIds.filter((id) => id !== userId);
    const selectedMap = { ...this.data.selectedUserMap };
    delete selectedMap[userId];
    const shareTargets = (this.data.shareTargets || []).filter(
      (target) =>
        !(target.target_type === 'user' && String(target.target_id) === userId)
    );
    const externalTargets = this.data.externalTargets.filter(
      (target) => String(target.target_id) !== userId
    );
    this.setData({
      selectedUserIds: selected,
      selectedUserMap: selectedMap,
      shareTargets,
      externalTargets
    });
  },

  buildTargets() {
    if (this.data.visibility !== 'shared') return [];
    const targets = this.data.selectedGroupIds.map((id) => ({
      target_type: 'group',
      target_id: String(id)
    }));
    this.data.selectedUserIds.forEach((id) => {
      targets.push({ target_type: 'user', target_id: id });
    });
    this.data.selectedPhones.forEach((phone) => {
      targets.push({ target_type: 'phone', target_id: phone });
    });
    return targets;
  },

  async save() {
    if (this.data.saving) return;

    const content = String(this.data.content || '').trim();
    if (!content) {
      wx.showToast({ title: '请输入收藏内容', icon: 'none' });
      return;
    }
    if (content.length > MAX_CONTENT_LENGTH) {
      wx.showToast({ title: `内容不能超过${MAX_CONTENT_LENGTH}字`, icon: 'none' });
      return;
    }

    const targets = this.buildTargets();
    if (this.data.visibility === 'shared' && !targets.length) {
      wx.showToast({ title: '请选择共享小组或成员', icon: 'none' });
      return;
    }

    this.setData({ saving: true });
    let itemId = this.data.id;

    try {
      if (itemId) {
        await app.request({
          url: `/api/favorites/${itemId}`,
          method: 'PUT',
          data: { content, tags: this.data.tags }
        });
      } else {
        const created = await app.request({
          url: '/api/favorites',
          method: 'POST',
          data: { content, tags: this.data.tags }
        });
        itemId = created.id;
        this.setData({ id: itemId, isEdit: true });
      }

      if (targets.length || this._wasEditing) {
        try {
          await app.request({
            url: `/api/favorites/${itemId}/shares`,
            method: 'PUT',
            data: { targets }
          });
        } catch (shareErr) {
          console.error('Favorite share save error:', shareErr);
          wx.showToast({
            title: '内容已保存，共享设置未生效，请重试',
            icon: 'none',
            duration: 2500
          });
          this.setData({ saving: false });
          return;
        }
      }

      wx.showToast({ title: '已保存', icon: 'success' });
      setTimeout(() => {
        const detailUrl = `/pages/favorites/detail?id=${itemId}`;
        if (this._wasEditing) {
          wx.navigateBack({
            fail: () => wx.redirectTo({ url: detailUrl })
          });
          return;
        }
        wx.redirectTo({ url: detailUrl });
      }, 500);
    } catch (err) {
      console.error('Favorite save error:', err);
      wx.showToast({ title: '保存失败', icon: 'none' });
    } finally {
      this.setData({ saving: false });
    }
  }
});
