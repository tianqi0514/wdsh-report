window.__ModuleLoader__.load({
  id: 'workdsh-plugin-1212zz-writing',
  factory: function (require) {
    const React = require('react');
    const descriptor = {
      id: 'workdsh.1212zz-writing',
      title: '1212zz-可研智写工作台',
      description: '政府投资类可研报告 Writing Harness 人机共编工作台（方案 C 混合直连）',
      protocolVersion: '1.0',
      layout: 'full-page',
      hostCompatibility: {
        sdk: '^1.0.0',
        harness: '0.2.1-rc.5'
      },
      capabilities: []
    };
    const inject = ['workdshWorkbenchClientRegistration', 'layout'];

    function Writing1212zzWorkbench() {
      return React.createElement(
        'div',
        {
          style: {
            display: 'flex',
            flexDirection: 'column',
            width: '100%',
            height: '100%',
            minHeight: 0
          }
        },
        React.createElement('iframe', {
          title: descriptor.title,
          'data-workbench-version': '0.6.0',
          src: '/apps/1212zz-writing/',
          style: {
            flex: 1,
            width: '100%',
            minHeight: 0,
            border: 0,
            backgroundColor: '#f5f5f7'
          },
          referrerPolicy: 'same-origin'
        })
      );
    }

    async function apply(ctx) {
      await ctx
        .get('workdshWorkbenchClientRegistration')
        .registerManaged(ctx, descriptor, Writing1212zzWorkbench);
      if (new URLSearchParams(location.search).get('1212zz-writing') === '1') {
        ctx.layout.selectPanel('workdsh-workbench:' + descriptor.id);
      }
    }

    return { inject, apply };
  }
});
