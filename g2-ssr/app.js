const http = require('http');
const url = require("url");
const util = require('util');
const { createChart } = require('@antv/g2-ssr');
const port = 3000;
const { getPieOptions } = require('./charts/pie.js');
const { getLineOptions } = require('./charts/line.js');
const { getColumnOptions } = require('./charts/column.js');
const { getBarOptions } = require('./charts/bar.js');
const { readableCategoryOptions } = require('./charts/readable.js');
const { readableGroupedOptions } = require('./charts/grouped.js');

http.createServer((req, res) => {
    res.statusCode = 200,
        res.setHeader('Content-Type', 'text/plain;charset=utf-8');
    if (req.method === 'GET') {
        toGet(req, res);
    } else if (req.method === 'POST') {
        toPost(req, res);
    }
}).listen(port, () => {
    console.info(`Server listening on: http://localhost:${port}`);
});

function getOptions(type, axis, data) {

    const base_options = {
        width: 640,
        height: 480,
        imageType: 'png',
        theme: {
            view: {
                viewFill: '#FFFFFF',
            },
        }
    }

    switch (type) {
        case 'bar':
            return getBarOptions(base_options, axis, data);
        case 'column':
            return getColumnOptions(base_options, axis, data);
        case 'line':
            return getLineOptions(base_options, axis, data);
        case 'pie':
            return getPieOptions(base_options, axis, data);
    }

    return base_options
}


// 创建 Chart 和配置
async function GenerateCharts(obj) {
    const axis = JSON.parse(obj.axis);
    const data = JSON.parse(obj.data);
    const base = readableCategoryOptions(getOptions(obj.type, axis, data), obj.type, axis, data, obj.title);
    const options = readableGroupedOptions(base, obj.type, axis, data, obj.title);
    const chart = await createChart(options);
    try {
        chart.exportToFile(obj.path || 'chart');
    } finally {
        chart.destroy();
    }
}

// -> get buffer


//获取GET请求内容
function toGet(req, res) {
    let data = 'GET请求内容：\n' + util.inspect(url.parse(req.url));
    res.end(data);
}

//获取POST请求内容、cookie
function toPost(req, res) {
    const bodyChunks = []
    req.on('data', function (chunk) {
        bodyChunks.push(chunk)
    }).on('end', async () => {
        try {
            const completeBodyBuffer = Buffer.concat(bodyChunks);
            await GenerateCharts(JSON.parse(completeBodyBuffer.toString('utf8')))
            res.end('complete');
        } catch (error) {
            console.error('Chart rendering failed:', error);
            res.statusCode = 400;
            res.end('chart rendering failed');
        }
    });
}
